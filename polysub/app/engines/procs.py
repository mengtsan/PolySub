"""子行程管理：啟動 asr-worker 與 mt-server、健康檢查、Windows Job Object、重啟（06 #8 #9）。

UI 行程不 import torch；asr-worker 用獨立的 venv-asr Python 啟動。
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import (ASR_PORT, MODELS, MT_MODELS, MT_PORT, QWEN_MODEL, QWEN_PORT, ROOT, TOOLS,
                      Settings, local_model_env)
from .http import get_json

log = logging.getLogger("polysub.procs")


# ------------------------------------------------------------------ Job Object
class _JobObject:
    """主程式結束或當機時，系統一併關閉綁進來的子行程（JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE）。"""

    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                wintypes.DWORD)
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        h = k32.CreateJobObjectW(None, None)
        if not h:
            log.warning("CreateJobObject 失敗：%s", ctypes.get_last_error())
            return
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000   # KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            log.warning("SetInformationJobObject 失敗：%s", ctypes.get_last_error())
        self.handle = h
        self._k32 = k32

    def bind(self, pid: int) -> bool:
        if not self.handle:
            return False
        PROCESS_SET_QUOTA, PROCESS_TERMINATE = 0x0100, 0x0001
        ph = self._k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if not ph:
            return False
        try:
            return bool(self._k32.AssignProcessToJobObject(self.handle, ph))
        finally:
            self._k32.CloseHandle(ph)


_JOB: _JobObject | None = None


def bind_to_this_process(pid: int) -> bool:
    """沿用 v1 的 _bind_to_this_process：子行程跟主程式同生共死。"""
    global _JOB
    if _JOB is None:
        _JOB = _JobObject()
    return _JOB.bind(pid)


# ------------------------------------------------------------------ 子行程
@dataclass
class Proc:
    name: str
    cmd: list[str]
    health_url: str
    cwd: str | None = None
    env: dict = field(default_factory=dict)
    popen: subprocess.Popen | None = None
    state: str = "stopped"          # stopped / starting / running / error
    message: str = ""
    log_path: Path | None = None

    @property
    def pid(self) -> int | None:
        return self.popen.pid if self.popen and self.popen.poll() is None else None

    def start(self):
        self.stop()
        env = {**os.environ, **local_model_env(), **self.env, "NO_PROXY": "127.0.0.1,localhost",
               "no_proxy": "127.0.0.1,localhost"}
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        logf = open(self.log_path, "ab") if self.log_path else subprocess.DEVNULL
        try:
            self.popen = subprocess.Popen(self.cmd, cwd=self.cwd, env=env, stdout=logf,
                                          stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                          creationflags=flags)
        except OSError as e:
            self.state, self.message = "error", f"無法啟動：{e}"
            return
        bind_to_this_process(self.popen.pid)
        self.state, self.message = "starting", "啟動中…"

    def stop(self, timeout: float = 5.0):
        p = self.popen
        self.popen = None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout)
            except subprocess.TimeoutExpired:
                p.kill()
        self.state = "stopped"

    def check(self) -> bool:
        if not self.popen:
            return False
        if self.popen.poll() is not None:
            self.state, self.message = "error", f"已結束（代碼 {self.popen.returncode}）"
            return False
        try:
            r = get_json(self.health_url, timeout=2.0)
        except Exception:  # noqa: BLE001
            return False
        ok = bool(r.get("ok", True)) and r.get("status", "ok") in ("ok", None)
        if ok:
            self.state, self.message = "running", "執行中"
        return ok

    def wait_ready(self, timeout: float) -> bool:
        t_end = time.time() + timeout
        while time.time() < t_end:
            if self.check():
                return True
            if self.state == "error":
                return False
            time.sleep(0.5)
        self.state, self.message = "error", "啟動逾時"
        return False


def find_llama_server(settings: Settings) -> str:
    cands = [settings.llama_server, str(TOOLS / "llama.cpp" / "llama-server.exe"),
             str(TOOLS / "llama.cpp" / "llama-server")]
    for c in cands:
        if c and Path(c).exists():
            return c
    return cands[1]


def find_gguf(settings: Settings) -> str:
    if settings.mt_gguf and Path(settings.mt_gguf).exists():
        return settings.mt_gguf
    repo = MT_MODELS.get(settings.mt_model, ("", ""))[1]
    for p in sorted(MODELS.glob("*.gguf")) if MODELS.exists() else []:
        if settings.mt_model.replace("hy-mt2-", "").lower() in p.name.lower():
            return str(p)
    # setup.ps1 下載到專案內的 Hugging Face 快取（models\hf）
    d = MODELS / "hf" / "hub" / ("models--" + repo.replace("/", "--"))
    for p in sorted(d.glob("snapshots/*/*Q4_K_M*.gguf")) if d.exists() else []:
        return str(p)
    return ""


def find_asr_python(settings: Settings) -> str:
    cands = [settings.asr_python, str(ROOT / "venv-asr" / "Scripts" / "python.exe"),
             str(ROOT / "venv-asr" / "bin" / "python")]
    for c in cands:
        if c and Path(c).exists():
            return c
    return sys.executable


def find_qwen_python() -> str | None:
    for c in (ROOT / "venv-qwen" / "Scripts" / "python.exe", ROOT / "venv-qwen" / "bin" / "python"):
        if c.exists():
            return str(c)
    return None


class Procs:
    """管理兩個子行程。所有方法都可以從背景執行緒呼叫。"""

    def __init__(self, settings: Settings, log_dir: Path):
        self.settings = settings
        log_dir.mkdir(parents=True, exist_ok=True)
        self.asr = Proc(
            "asr-worker",
            [find_asr_python(settings), "-u", str(ROOT / "workers" / "asr_worker.py"),
             "--port", str(ASR_PORT), "--model", settings.asr_model,
             "--ffmpeg", str(TOOLS / "ffmpeg" / "ffmpeg.exe")],
            f"http://127.0.0.1:{ASR_PORT}/health", cwd=str(ROOT),
            log_path=log_dir / "asr-worker.log")
        self.mt = Proc("mt-server", self._mt_cmd(), f"http://127.0.0.1:{MT_PORT}/health",
                       log_path=log_dir / "mt-server.log")
        qpy = find_qwen_python()
        self.qwen = Proc(
            "qwen-asr",
            [qpy or "", "-u", str(ROOT / "workers" / "asr_worker.py"), "--port", str(QWEN_PORT),
             "--model", QWEN_MODEL, "--ffmpeg", str(TOOLS / "ffmpeg" / "ffmpeg.exe")],
            f"http://127.0.0.1:{QWEN_PORT}/health", cwd=str(ROOT),
            log_path=log_dir / "qwen-asr.log") if qpy else None
        self._lock = threading.Lock()

    def _mt_cmd(self) -> list[str]:
        return [find_llama_server(self.settings), "-m", find_gguf(self.settings),
                "--host", "127.0.0.1", "--port", str(MT_PORT), "-c", "8192", "-ngl", "99",
                "-np", "1"]

    def start_all(self, timeout: float = 600.0) -> None:
        with self._lock:
            # 依序啟動：避免兩個 CUDA context 同時初始化
            self.asr.start()
            self.asr.wait_ready(timeout)
            if not find_gguf(self.settings):
                self.mt.state, self.mt.message = "error", "找不到 Hy-MT2 GGUF（請執行 setup.ps1）"
                return
            self.mt.cmd = self._mt_cmd()
            self.mt.start()
            self.mt.wait_ready(timeout)

    def restart(self, which: str, timeout: float = 600.0) -> bool:
        p = self.asr if which in ("asr", "asr-worker") else self.mt
        with self._lock:
            log.warning("重啟 %s", p.name)
            if p is self.mt:
                p.cmd = self._mt_cmd()
            if p is self.asr:
                p.cmd[p.cmd.index("--model") + 1] = self.settings.asr_model
            p.start()
            return p.wait_ready(timeout)

    def ensure_qwen(self, timeout: float = 600.0) -> bool:
        """第一次需要備援時才啟動 qwen-asr 子行程（呼叫端已持有 GPU 鎖，不會跟其他 GPU 工作重疊）。"""
        if not self.qwen:
            return False
        if self.qwen.pid and self.qwen.state == "running":
            return True
        with self._lock:
            if self.qwen.pid and self.qwen.check():
                return True
            self.qwen.start()
            return self.qwen.wait_ready(timeout)

    def stop_all(self):
        self.asr.stop()
        self.mt.stop()
        if self.qwen:
            self.qwen.stop()

    def pids(self) -> dict[str, int | None]:
        d = {"asr-worker": self.asr.pid, "mt-server": self.mt.pid}
        if self.qwen and self.qwen.pid:
            d["qwen-asr"] = self.qwen.pid
        return d
