"""用 NVML（pynvml）讀 VRAM：UI 行程不需要 CUDA runtime（02 §4）。"""
from __future__ import annotations

_nv = None


def _init():
    global _nv
    if _nv is None:
        try:
            import pynvml
            pynvml.nvmlInit()
            _nv = pynvml
        except Exception:  # noqa: BLE001
            _nv = False
    return _nv


def vram_report(pids: dict[str, int | None]) -> str:
    nv = _init()
    if not nv:
        return "無法讀取 NVML（pynvml 未安裝或沒有 NVIDIA 驅動）"
    try:
        h = nv.nvmlDeviceGetHandleByIndex(0)
        name = nv.nvmlDeviceGetName(h)
        name = name.decode() if isinstance(name, bytes) else name
        mem = nv.nvmlDeviceGetMemoryInfo(h)
        per = {}
        for getter in ("nvmlDeviceGetComputeRunningProcesses",
                       "nvmlDeviceGetGraphicsRunningProcesses"):
            try:
                for p in getattr(nv, getter)(h):
                    if p.usedGpuMemory:
                        per[p.pid] = max(per.get(p.pid, 0), p.usedGpuMemory)
            except Exception:  # noqa: BLE001
                pass
        rows = [f"<b>{name}</b>　已用 {mem.used / 2**30:.1f} / {mem.total / 2**30:.1f} GB"]
        for label, pid in pids.items():
            if pid is None:
                rows.append(f"{label}：未執行")
            elif pid in per:
                rows.append(f"{label}（PID {pid}）：{per[pid] / 2**30:.2f} GB")
            else:
                rows.append(f"{label}（PID {pid}）：WDDM 模式下無法分行程統計")
        return "<br>".join(rows)
    except Exception as e:  # noqa: BLE001
        return f"NVML 錯誤：{e}"
