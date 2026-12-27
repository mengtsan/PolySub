"""全域設定、路徑與語言表。UI 行程與核心共用；只用標準函式庫。"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "PolySub"
ROOT = Path(__file__).resolve().parent.parent          # polysub/
TOOLS = ROOT / "tools"
MODELS = ROOT / "models"


def local_model_env() -> dict[str, str]:
    """模型都在專案內（setup.ps1 下載到 models\\）；執行時不連網（全程離線）。"""
    return {"HF_HOME": str(MODELS / "hf"), "TORCH_HOME": str(MODELS / "torch"),
            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}

ASR_PORT = 47801
MT_PORT = 47802
QWEN_PORT = 47803      # Qwen3-ASR 備援：獨立 venv-qwen 的 asr-worker（transformers 版本與 Transcribe 2 衝突）
QWEN_MODEL = "qwen3-asr-1.7b"

ASR_TIMEOUT_S = 120.0
MT_TIMEOUT_S = 60.0
MAX_CONSECUTIVE_FAILURES = 3

# 人聲強化濾鏡（06 #13，v1 實測最穩定）
VOICE_FILTER = "highpass=f=80,lowpass=f=7500,afftdn=nf=-25,dynaudnorm=f=200:g=15:p=0.7"


def data_dir() -> Path:
    """字幕快取、設定、記錄檔放在專案內的 data\\（可用 POLYSUB_DATA 覆寫）。
    不用 03 §6 的 %APPDATA%\\PolySub：那裡可能已經有別的程式（同名的其他實作）的 cache.db，
    結構不同會造成寫入失敗。"""
    p = Path(os.environ.get("POLYSUB_DATA") or (ROOT / "data"))
    p.mkdir(parents=True, exist_ok=True)
    return p


# --- 語言 ---------------------------------------------------------------
# Transcribe 2 支援的 14 種來源語言（02 §1）
TRANSCRIBE_LANGS = {"ar", "de", "el", "en", "es", "fr", "it", "ja", "ko",
                    "nl", "pl", "pt", "vi", "zh"}

# Hy-MT2 目標語言：code → (介面顯示名, 提示詞用的中文名)。
# 依 Hy-MT 系列公開的 33 種整理；實作時以官方模型卡為準（prompts/hy_mt2_prompts.md §3）。
MT_LANGS: dict[str, tuple[str, str]] = {
    "zh-Hant": ("繁體中文", "繁體中文"),
    "zh": ("简体中文", "簡體中文"),
    "en": ("English", "英語"),
    "ja": ("日本語", "日語"),
    "ko": ("한국어", "韓語"),
    "fr": ("Français", "法語"),
    "de": ("Deutsch", "德語"),
    "es": ("Español", "西班牙語"),
    "pt": ("Português", "葡萄牙語"),
    "it": ("Italiano", "義大利語"),
    "ru": ("Русский", "俄語"),
    "ar": ("العربية", "阿拉伯語"),
    "tr": ("Türkçe", "土耳其語"),
    "th": ("ไทย", "泰語"),
    "vi": ("Tiếng Việt", "越南語"),
    "ms": ("Bahasa Melayu", "馬來語"),
    "id": ("Bahasa Indonesia", "印尼語"),
    "tl": ("Filipino", "菲律賓語"),
    "hi": ("हिन्दी", "印地語"),
    "pl": ("Polski", "波蘭語"),
    "cs": ("Čeština", "捷克語"),
    "nl": ("Nederlands", "荷蘭語"),
    "km": ("ខ្មែរ", "高棉語"),
    "my": ("မြန်မာ", "緬甸語"),
    "fa": ("فارسی", "波斯語"),
    "gu": ("ગુજરાતી", "古吉拉特語"),
    "ur": ("اردو", "烏爾都語"),
    "te": ("తెలుగు", "泰盧固語"),
    "mr": ("मराठी", "馬拉地語"),
    "he": ("עברית", "希伯來語"),
    "bn": ("বাংলা", "孟加拉語"),
    "ta": ("தமிழ்", "坦米爾語"),
    "uk": ("Українська", "烏克蘭語"),
}

SRC = "src"   # 代表「原文」字幕軌


def lang_display(code: str | None) -> str:
    if code in (None, SRC):
        return "原文"
    return MT_LANGS.get(code, (code, code))[0]


def lang_short(code: str) -> str:
    """控制列小按鈕上的簡稱。"""
    return {"zh-Hant": "繁中", "zh": "简中", "en": "EN", "ja": "日本語",
            "ko": "한국어", SRC: "原文"}.get(code, code.upper())


ASR_MODELS = {
    "transcribe2": "Cohere Transcribe 2 · 2B · BF16",
    "transcribe2-nano": "Cohere Transcribe 2 Nano · 450M",
    "qwen3-asr-1.7b": "Qwen3-ASR 1.7B（備援）",
}
MT_MODELS = {
    "hy-mt2-7b": ("Hy-MT2-7B · Q4_K_M", "tencent/Hy-MT2-7B-GGUF"),
    "hy-mt2-30b-a3b": ("Hy-MT2-30B-A3B · Q4_K_M", "tencent/Hy-MT2-30B-A3B-GGUF"),
}


# --- 使用者設定 -----------------------------------------------------------
@dataclass
class Settings:
    # 辨識
    asr_model: str = "transcribe2"
    src_lang: str | None = None            # None = 自動偵測後鎖定
    transcript_mode: str = "verbatim"      # verbatim / clean
    voice_filter: bool = True
    asr_fallback: bool = True
    asr_window_s: float = 30.0
    asr_overlap_s: float = 5.0
    # 翻譯
    mt_model: str = "hy-mt2-7b"
    mt_batch: int = 20
    mt_context: int = 5
    mt_temperature: float = 0.2            # Phase 0 定案前的暫定值
    background_other_langs: bool = True
    taiwan_terms: bool = True
    max_active_tracks: int = 4
    default_main: str = "zh-Hant"
    default_sub: str = SRC
    # 播放
    wait_when_behind: bool = True          # F3.2：True=暫停等待，False=先顯示原文
    resume_lead_s: float = 5.0
    hwdec: str = "auto-safe"
    fullscreen_progress_bar: bool = True
    # 字幕外觀
    main_font: str = "Noto Sans TC"
    main_size: int = 36
    main_color: str = "#FFFFFF"
    sub_font: str = "Noto Sans TC"
    sub_size: int = 21
    sub_color: str = "#F2E6A6"
    outline: float = 2.5
    bottom_margin: int = 40
    fs_main_size: int = 44
    fs_sub_size: int = 26
    fs_bottom_margin: int = 64
    # 匯出
    sidecar_auto: bool = False
    sidecar_format: str = "srt"
    # 路徑（setup 之後可以覆寫）
    llama_server: str = ""
    mt_gguf: str = ""
    asr_python: str = ""
    extra: dict = field(default_factory=dict)

    @classmethod
    def path(cls) -> Path:
        return data_dir() / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            raw = json.loads(cls.path().read_text(encoding="utf-8"))
            names = {f.name for f in fields(cls)}
            for k, v in raw.items():
                if k in names:
                    setattr(s, k, v)
        except (OSError, ValueError):
            pass
        return s

    def save(self) -> None:
        self.path().write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2),
                               encoding="utf-8")
