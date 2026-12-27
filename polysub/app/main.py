"""PolySub 進入點。

    python -m app.main [影片] [--fake-engines] [--no-procs]

--fake-engines：不啟動 GPU 子行程，用模擬引擎（UI 示範與測試；字幕內容是假的）。
UI 行程不 import torch / CUDA（硬性規則 1）；GPU 工作只在 asr-worker 與 mt-server 子行程內。
"""
from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import ASR_MODELS, MT_MODELS, Settings, data_dir  # noqa: E402
from app.core.cache import Cache  # noqa: E402
from app.core.orchestrator import Orchestrator, Runner  # noqa: E402

log = logging.getLogger("polysub")


class AppContext:
    """組裝設定、快取、引擎 client、子行程、Orchestrator 與 Runner。"""

    def __init__(self, fake: bool = False, start_procs: bool = True):
        self.settings = Settings.load()
        self.cache = Cache(data_dir() / "cache.db")
        self.fake = fake
        self.procs = None
        if not fake and start_procs:
            from app.engines.procs import Procs
            self.procs = Procs(self.settings, data_dir() / "logs")
        if fake:
            from app.engines.fake import FakeAsr, FakeMt
            self.asr = FakeAsr(duration=6 * 3600, realtime=True)
            self.mt = FakeMt(realtime=True)
        else:
            from app.engines.asr_client import AsrClient
            from app.engines.mt_client import MtClient
            self.asr = AsrClient(model=self.settings.asr_model,
                                 ensure_fallback=self.procs.ensure_qwen if self.procs else None)
            self.mt = MtClient(model=self.settings.mt_model,
                               temperature=self.settings.mt_temperature)
        self.orch = Orchestrator(self.cache, self.settings, self.asr, self.mt,
                                 restart_hook=self._restart_from_runner)
        self.runner = Runner(self.orch)
        if self.procs:
            self.runner.pause(True)          # 子行程就緒前不送工作
            threading.Thread(target=self._boot, daemon=True, name="procs-boot").start()
        self.runner.start()

    def _boot(self):
        try:
            self.procs.start_all()
        finally:
            self.runner.pause(False)

    # --- 子行程 ---
    def _restart_from_runner(self, kind: str):
        # 在 Runner 執行緒內呼叫：同步重啟（期間不會有其他 GPU 工作）
        if self.procs:
            self.procs.restart(kind)

    def restart(self, which: str):
        if not self.procs:
            return

        def run():
            self.runner.pause(True)
            with self.orch.scheduler.gpu_lock:      # 等執行中的請求完成
                self.procs.restart(which)
            self.runner.pause(False)
        threading.Thread(target=run, daemon=True).start()

    def procs_state(self) -> dict:
        if self.fake:
            return {"asr-worker": ("running", "asr-worker 模擬中"),
                    "mt-server": ("running", "mt-server 模擬中")}
        if not self.procs:
            return {"asr-worker": ("stopped", "asr-worker 未啟動"),
                    "mt-server": ("stopped", "mt-server 未啟動")}
        return {p.name: (p.state, f"{p.name} {p.message}") for p in (self.procs.asr, self.procs.mt)}

    def pids(self) -> dict:
        return self.procs.pids() if self.procs else {"asr-worker": None, "mt-server": None}

    def model_label(self) -> str:
        if self.fake:
            return "模擬引擎（非真實字幕）"
        a = ASR_MODELS.get(self.settings.asr_model, "").split("·")[0].replace("Cohere ", "")
        m = MT_MODELS.get(self.settings.mt_model, ("",))[0].split("·")[0]
        return f"{a.strip()} · {m.strip()}"

    def apply_engine_settings(self, old: Settings, new: Settings):
        """F6.6：切換模型時保留播放位置，不重新解碼；已快取的字幕保留（標註模型）。"""
        if self.fake:
            return
        self.mt.temperature = new.mt_temperature
        asr_changed = old.asr_model != new.asr_model
        mt_changed = old.mt_model != new.mt_model or old.mt_gguf != new.mt_gguf
        if not (asr_changed or mt_changed):
            return

        def run():
            self.runner.pause(True)
            with self.orch.scheduler.gpu_lock:
                if asr_changed:
                    try:
                        self.asr.load(new.asr_model)
                    except Exception as e:  # noqa: BLE001
                        log.error("切換 ASR 模型失敗：%s", e)
                if mt_changed and self.procs:
                    self.mt.model = new.mt_model
                    self.procs.restart("mt")
            self.runner.pause(False)
        threading.Thread(target=run, daemon=True).start()

    def shutdown(self):
        self.runner.stop(timeout=3.0)
        try:
            self.orch.flush_coverage()
        except Exception:  # noqa: BLE001
            pass
        if self.procs:
            self.procs.stop_all()
        self.cache.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="polysub")
    ap.add_argument("video", nargs="?")
    ap.add_argument("--fake-engines", action="store_true", help="用模擬引擎（不需要 GPU）")
    ap.add_argument("--no-procs", action="store_true", help="不啟動子行程（連到已在執行的）")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(data_dir() / "polysub.log", encoding="utf-8"),
                                  logging.StreamHandler()])

    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication

    from app.ui.main_window import MainWindow
    from app.ui.theme import QSS

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("PolySub")
    app.setStyleSheet(QSS)
    import locale
    locale.setlocale(locale.LC_NUMERIC, "C")       # libmpv 要求
    ctx = AppContext(fake=a.fake_engines, start_procs=not a.no_procs)
    win = MainWindow(ctx)
    win.show()
    if a.video:
        win.open_file(a.video)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
