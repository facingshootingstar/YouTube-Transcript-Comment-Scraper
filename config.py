"""
config.py — Centralized configuration for YouTube Transcript + Comment Scraper.
Loads secrets from .env and exposes typed settings used across every module.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# ─── Load .env from project root ────────────────────────────────────────────
load_dotenv(Path(__file__).resolve().parent / ".env")

# ─── YouTube Data API v3 ────────────────────────────────────────────────────
YOUTUBE_API_KEY: str = os.getenv("YOUTUBE_API_KEY", "")

# ─── Output Settings ────────────────────────────────────────────────────────
OUTPUT_DIR: str = os.getenv("OUTPUT_DIR", "output")
OUTPUT_FORMAT: str = os.getenv("OUTPUT_FORMAT", "json")          # json | csv | both
PRETTY_JSON: bool = os.getenv("PRETTY_JSON", "true").lower() == "true"

# ─── Scraping Behaviour ─────────────────────────────────────────────────────
MAX_COMMENTS: int = int(os.getenv("MAX_COMMENTS", "500"))        # 0 = unlimited
MAX_REPLIES: int = int(os.getenv("MAX_REPLIES", "50"))           # per top-level comment
COMMENT_SORT: str = os.getenv("COMMENT_SORT", "relevance")      # relevance | time
TRANSCRIPT_LANGS: list[str] = os.getenv(
    "TRANSCRIPT_LANGS", "en,en-US"
).split(",")

# ─── Rate-Limiting / Resilience ─────────────────────────────────────────────
REQUEST_DELAY: float = float(os.getenv("REQUEST_DELAY", "0.5"))  # seconds
MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "3"))
RETRY_BACKOFF: float = float(os.getenv("RETRY_BACKOFF", "2.0"))  # exponential

# ─── Logging ─────────────────────────────────────────────────────────────────
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
LOG_FILE: str = os.getenv("LOG_FILE", "scraper.log")

# ─── Proxy (optional) ───────────────────────────────────────────────────────
PROXY_URL: str | None = os.getenv("PROXY_URL")                   # http://host:port

# ─── Validation ──────────────────────────────────────────────────────────────
def validate() -> list[str]:
    """Return a list of human-readable config warnings (empty = all good)."""
    warnings: list[str] = []
    if not YOUTUBE_API_KEY:
        warnings.append(
            "YOUTUBE_API_KEY is missing. Comments, likes & channel data "
            "require a valid API key. Transcript-only mode will still work."
        )
    if OUTPUT_FORMAT not in ("json", "csv", "both"):
        warnings.append(
            f"OUTPUT_FORMAT '{OUTPUT_FORMAT}' is invalid. Use json, csv, or both."
        )
    return warnings
