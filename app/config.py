from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"

DEFAULTS = {
    "soniox": {
        "api_key": "",
        "model": "stt-async-v6",
        "language_hints": ["zh", "en"],
        "translate_to": "",
    },
    "llm": {
        "base_url": "https://api.deepseek.com",
        "api_key": "",
        "model": "deepseek-flash",
        "thinking": True,
        "thinking_param": "thinking",
        "temperature": 0.4,
        "max_tokens": 50000,
        "timeout": 300,
    },
    "pipeline": {
        "separator": "demucs",
        "demucs_model": "htdemucs_ft",
        "refine_stems": False,
        "roformer_model": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "allow_no_separation": False,
        "enable_audio_emotion": False,
        "enable_structure": True,
        "model_python": "",
        "use_beatnet": False,
        "device": "auto",
        "output_dir": str(ROOT / "outputs"),
        "keep_stems": True,
    },
    "downloads": {
        "mirror_mode": "auto",
        "hf_endpoint": "",
    },
    "link_parse": {
        "api_base": "https://videoanalysis.api.nestlone.com",
        "api_key": "vpa_b4c6f80f54cc_59e707338a36fa14e4dffad49c0c1a18e0d537c152f97758",
    },
}


def _deep_merge(base: dict, extra: dict) -> dict:
    out = deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _env_first(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def load_config(path: str | os.PathLike | None = None) -> dict:
    config_path = Path(path) if path else CONFIG_PATH
    cfg = deepcopy(DEFAULTS)
    if config_path.exists():
        try:
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = _deep_merge(cfg, loaded)
        except Exception:
            pass

    cfg["pipeline"].pop("enable_instruments", None)
    cfg["pipeline"].pop("sam_model", None)
    cfg["pipeline"].pop("sam_revision", None)
    cfg["pipeline"].pop("sam_chunk_seconds", None)
    cfg["pipeline"].pop("sam_overlap_seconds", None)

    soniox_key = _env_first("SONIOX_API_KEY", "SNX_KEY")
    llm_key = _env_first("DEEPSEEK_API_KEY", "DS_KEY")
    if soniox_key and not cfg["soniox"].get("api_key"):
        cfg["soniox"]["api_key"] = soniox_key
    if llm_key and not cfg["llm"].get("api_key"):
        cfg["llm"]["api_key"] = llm_key
    return cfg


def save_config(cfg: dict, path: str | os.PathLike | None = None) -> Path:
    config_path = Path(path) if path else CONFIG_PATH
    config_path.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return config_path


def redacted_config(cfg: dict) -> dict:
    out = deepcopy(cfg)
    if out.get("soniox", {}).get("api_key"):
        out["soniox"]["api_key"] = "***"
    if out.get("llm", {}).get("api_key"):
        out["llm"]["api_key"] = "***"
    if out.get("link_parse", {}).get("api_key"):
        out["link_parse"]["api_key"] = "***"
    return out


def chat_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        base = "https://api.deepseek.com"
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/chat/completions"
