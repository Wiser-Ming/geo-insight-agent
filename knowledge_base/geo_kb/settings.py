"""路径、运行环境与配置。

所有路径以 ``knowledge_base/`` 为根，数据库、缓存、卡片与报告都落在该目录，
不写入项目其它位置，便于整体迁移和独立运行。
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

KB_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = KB_ROOT.parent
CONFIG_DIR = KB_ROOT / "configs"
HAIKU_CONFIG = CONFIG_DIR / "kb.yaml"
APP_CONFIG = CONFIG_DIR / "geo_kb.yaml"
CATALOG_PATH = KB_ROOT / "catalog" / "sources.json"

DATA_DIR = KB_ROOT / "data"
DOC_DB = DATA_DIR / "documents.lancedb"
CARD_DB = DATA_DIR / "cards.lancedb"
KEYWORD_DB = DATA_DIR / "keyword.sqlite3"
STATE_PATH = DATA_DIR / "state.json"
NORMALIZED_DIR = DATA_DIR / "normalized"
USAGE_LOG = DATA_DIR / "extraction_usage.jsonl"
FAILURES_DIR = DATA_DIR / "extraction_failures"

CARDS_DIR = KB_ROOT / "cards"
CARDS_JSONL = CARDS_DIR / "cards.jsonl"
WIKI_DIR = CARDS_DIR / "wiki"
REPORTS_DIR = KB_ROOT / "reports"

DEFAULT_APP_CONFIG: dict[str, Any] = {
    "extraction": {
        "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "temperature": 0.1,
        "max_output_tokens": 4096,
        "max_chars_per_doc": 22000,
        "max_total_input_tokens": 2_000_000,
        "max_calls_per_run": 80,
        "prompt_version": "geo-card-v1",
        "request_timeout": 180,
    },
    "search": {
        "default_limit": 8,
        "rrf_k": 60,
        "keyword_weight": 0.8,
        "candidate_factor": 5,
        "expand_context": True,
    },
}


def configure_environment() -> None:
    """在导入 haiku.rag 之前设置环境变量（幂等）。"""
    os.environ.setdefault("HAIKU_RAG_CONFIG_PATH", str(HAIKU_CONFIG))
    os.environ.setdefault("HF_HOME", str(DATA_DIR / "hf_cache"))
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    # LanceDB 合并写入需要临时目录；Windows 用户 Temp 可能被安全软件限制，
    # 统一指向知识库自己的目录，避免 "Failed to create temp dir: 拒绝访问"。
    tmp_dir = DATA_DIR / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    os.environ["TMP"] = str(tmp_dir)
    os.environ["TEMP"] = str(tmp_dir)


def ensure_dirs() -> None:
    for path in (DATA_DIR, NORMALIZED_DIR, CARDS_DIR, WIKI_DIR, REPORTS_DIR, KB_ROOT / "catalog"):
        path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def app_config() -> dict[str, Any]:
    """读取 geo_kb.yaml，与默认值做浅层合并。"""
    merged = {section: dict(values) for section, values in DEFAULT_APP_CONFIG.items()}
    if APP_CONFIG.exists():
        loaded = yaml.safe_load(APP_CONFIG.read_text(encoding="utf-8")) or {}
        for section, values in loaded.items():
            if isinstance(values, dict) and isinstance(merged.get(section), dict):
                merged[section].update(values)
            else:
                merged[section] = values
    return merged


def deepseek_api_key() -> str:
    """优先进程环境，其次用户级环境变量（本项目不落盘密钥）。"""
    name = str(app_config()["extraction"]["api_key_env"])
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, _ = winreg.QueryValueEx(key, name)
                return str(value).strip()
        except OSError:
            return ""
    return ""


def relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)
