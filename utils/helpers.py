"""
utils/helpers.py — Shared utility functions for the YouTube scraper.
Handles URL parsing, file I/O, timestamp formatting, and data sanitisation.
"""

import csv
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console

import config

console = Console()
logger = logging.getLogger("yt_scraper")

# ─── Logging Bootstrap ───────────────────────────────────────────────────────

def setup_logging() -> None:
    """Configure root + project logger with file and rich-console handlers."""
    fmt = "%(asctime)s │ %(levelname)-8s │ %(name)s │ %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    logging.basicConfig(level=config.LOG_LEVEL, format=fmt, datefmt=datefmt)

    # File handler
    fh = logging.FileHandler(config.LOG_FILE, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
    logging.getLogger().addHandler(fh)

    logger.info("Logging initialised  (level=%s, file=%s)", config.LOG_LEVEL, config.LOG_FILE)


# ─── URL / ID Parsers ────────────────────────────────────────────────────────

_VIDEO_RE = re.compile(
    r"(?:youtu\.be/|youtube\.com/(?:watch\?.*v=|embed/|v/|shorts/))([A-Za-z0-9_-]{11})"
)
_PLAYLIST_RE = re.compile(
    r"youtube\.com/(?:playlist\?|watch\?.*&)list=([A-Za-z0-9_-]+)"
)
_CHANNEL_RE = re.compile(
    r"youtube\.com/(?:channel/|c/|@)([A-Za-z0-9_-]+)"
)


def extract_video_id(url_or_id: str) -> str | None:
    """Extract an 11-char video ID from a URL or return the raw ID if valid."""
    url_or_id = url_or_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url_or_id):
        return url_or_id
    m = _VIDEO_RE.search(url_or_id)
    return m.group(1) if m else None


def extract_playlist_id(url: str) -> str | None:
    """Extract a playlist ID from a YouTube URL."""
    m = _PLAYLIST_RE.search(url)
    return m.group(1) if m else None


def extract_channel_handle(url: str) -> str | None:
    """Extract a channel handle or ID from a YouTube URL."""
    m = _CHANNEL_RE.search(url)
    return m.group(1) if m else None


def is_playlist_url(url: str) -> bool:
    """True when the URL contains a playlist list= parameter."""
    return bool(_PLAYLIST_RE.search(url))


# ─── Timestamp Helpers ────────────────────────────────────────────────────────

def iso_now() -> str:
    """Current UTC timestamp in ISO-8601."""
    return datetime.now(timezone.utc).isoformat()


def format_duration(iso_duration: str) -> str:
    """Convert ISO 8601 duration (PT1H2M3S) to human-readable (1:02:03)."""
    match = re.match(
        r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_duration or ""
    )
    if not match:
        return iso_duration or "N/A"
    h, m, s = (int(g) if g else 0 for g in match.groups())
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def seconds_to_timestamp(seconds: float) -> str:
    """Convert float seconds to HH:MM:SS.mmm."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    if h:
        return f"{h}:{m:02d}:{s:06.3f}"
    return f"{m}:{s:06.3f}"


# ─── Text Sanitisation ───────────────────────────────────────────────────────

def sanitise_filename(name: str, max_len: int = 80) -> str:
    """Remove filesystem-unsafe characters and truncate."""
    name = re.sub(r'[\\/*?:"<>|]', "", name)
    name = name.strip(". ")
    return name[:max_len] if name else "untitled"


def clean_text(text: str) -> str:
    """Collapse whitespace and strip surrounding junk."""
    return re.sub(r"\s+", " ", text).strip()


# ─── File I/O ─────────────────────────────────────────────────────────────────

def ensure_output_dir(sub: str = "") -> Path:
    """Create and return the output directory (or a subdirectory)."""
    path = Path(config.OUTPUT_DIR) / sub
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_json(data: Any, filepath: Path) -> Path:
    """Write *data* as (optionally pretty) JSON."""
    indent = 2 if config.PRETTY_JSON else None
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent, default=str)
    logger.info("Saved JSON  → %s (%s bytes)", filepath, filepath.stat().st_size)
    return filepath


def save_csv(rows: list[dict], filepath: Path) -> Path:
    """Write a list of flat dicts to CSV with auto-detected headers."""
    if not rows:
        logger.warning("No rows to save – skipping %s", filepath)
        return filepath
    headers = list(rows[0].keys())
    with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    logger.info("Saved CSV   → %s (%d rows)", filepath, len(rows))
    return filepath


def export_data(data: Any, name: str, sub: str = "") -> list[Path]:
    """Save data in the format(s) specified by config.OUTPUT_FORMAT."""
    out = ensure_output_dir(sub)
    paths: list[Path] = []
    fmt = config.OUTPUT_FORMAT.lower()

    if fmt in ("json", "both"):
        paths.append(save_json(data, out / f"{name}.json"))
    if fmt in ("csv", "both"):
        flat = data if isinstance(data, list) else [data]
        paths.append(save_csv(flat, out / f"{name}.csv"))
    return paths


# ─── Retry Decorator ─────────────────────────────────────────────────────────

def retry_on_exception(
    max_retries: int = config.MAX_RETRIES,
    backoff: float = config.RETRY_BACKOFF,
    exceptions: tuple = (Exception,),
):
    """Decorator: retry a function with exponential backoff."""

    def decorator(func):
        def wrapper(*args, **kwargs):
            last_exc: Exception | None = None
            for attempt in range(1, max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    wait = backoff ** attempt
                    logger.warning(
                        "Attempt %d/%d for %s failed (%s). Retrying in %.1fs …",
                        attempt,
                        max_retries,
                        func.__name__,
                        exc,
                        wait,
                    )
                    time.sleep(wait)
            raise last_exc  # type: ignore[misc]
        return wrapper
    return decorator


# ─── Progress / Display ──────────────────────────────────────────────────────

def print_banner() -> None:
    """Print a startup banner."""
    console.print(
        "\n[bold cyan]╔══════════════════════════════════════════════════════╗[/]"
    )
    console.print(
        "[bold cyan]║[/]  [bold white]YouTube Transcript + Comment Scraper[/]"
        "              [bold cyan]║[/]"
    )
    console.print(
        "[bold cyan]║[/]  [dim]v1.0.0 · github.com/facingshootingstar[/]"
        "          [bold cyan]║[/]"
    )
    console.print(
        "[bold cyan]╚══════════════════════════════════════════════════════╝[/]\n"
    )


def print_summary(stats: dict) -> None:
    """Print a final summary table after scraping."""
    console.print("\n[bold green]── Scrape Summary ─────────────────────────────[/]")
    for key, value in stats.items():
        console.print(f"  [cyan]{key:<24}[/] {value}")
    console.print("[bold green]───────────────────────────────────────────────[/]\n")
