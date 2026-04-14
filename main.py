#!/usr/bin/env python3
"""
main.py — CLI entry-point for the YouTube Transcript + Comment Scraper.

Usage:
    # Single video
    python main.py "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    # Playlist
    python main.py "https://www.youtube.com/playlist?list=PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf"

    # Multiple URLs
    python main.py URL1 URL2 URL3

    # Transcript only (no API key needed)
    python main.py --transcript-only "https://youtu.be/dQw4w9WgXcQ"

    # Custom output format
    python main.py --format csv "https://youtu.be/dQw4w9WgXcQ"

    # Batch from file (one URL per line)
    python main.py --batch urls.txt
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)

import config
from scraper import YouTubeScraper
from utils.helpers import (
    export_data,
    extract_video_id,
    is_playlist_url,
    iso_now,
    print_banner,
    print_summary,
    sanitise_filename,
    setup_logging,
)

console = Console()


# ─── Argument Parser ─────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="yt-scraper",
        description="YouTube Transcript + Comment Scraper — extract transcripts, "
        "comments, likes, replies, and channel data from any video or playlist.",
    )
    p.add_argument(
        "urls",
        nargs="*",
        help="One or more YouTube video/playlist URLs (or 11-char video IDs).",
    )
    p.add_argument(
        "--batch", "-b",
        type=str,
        default=None,
        help="Path to a text file with one URL per line.",
    )
    p.add_argument(
        "--transcript-only", "-t",
        action="store_true",
        default=False,
        help="Scrape transcripts only (no API key required).",
    )
    p.add_argument(
        "--no-comments",
        action="store_true",
        default=False,
        help="Skip comment scraping.",
    )
    p.add_argument(
        "--no-channel",
        action="store_true",
        default=False,
        help="Skip channel info scraping.",
    )
    p.add_argument(
        "--format", "-f",
        choices=["json", "csv", "both"],
        default=None,
        help="Override OUTPUT_FORMAT from .env.",
    )
    p.add_argument(
        "--output", "-o",
        type=str,
        default=None,
        help="Override OUTPUT_DIR from .env.",
    )
    p.add_argument(
        "--max-comments",
        type=int,
        default=None,
        help="Override MAX_COMMENTS from .env.",
    )
    p.add_argument(
        "--languages", "-l",
        type=str,
        default=None,
        help="Comma-separated list of preferred transcript languages (e.g. en,es,fr).",
    )
    return p


# ─── Main Logic ──────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    setup_logging()
    print_banner()

    parser = build_parser()
    args = parser.parse_args(argv)

    # ── Apply CLI overrides ──────────────────────────────────────────────
    if args.format:
        config.OUTPUT_FORMAT = args.format
    if args.output:
        config.OUTPUT_DIR = args.output
    if args.max_comments is not None:
        config.MAX_COMMENTS = args.max_comments
    if args.languages:
        config.TRANSCRIPT_LANGS = [l.strip() for l in args.languages.split(",")]

    # ── Validate config early ────────────────────────────────────────────
    warnings = config.validate()
    for w in warnings:
        console.print(f"[yellow]⚠  {w}[/]")

    # ── Gather URLs ──────────────────────────────────────────────────────
    urls: list[str] = list(args.urls or [])
    if args.batch:
        batch_path = Path(args.batch)
        if not batch_path.is_file():
            console.print(f"[red]✗ Batch file not found: {batch_path}[/]")
            return 1
        urls.extend(
            line.strip()
            for line in batch_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        )

    if not urls:
        console.print("[red]✗ No URLs provided. Use --help for usage info.[/]")
        return 1

    console.print(f"[bold]Targets:[/] {len(urls)} URL(s) queued\n")

    # ── Initialise scraper ───────────────────────────────────────────────
    scraper = YouTubeScraper()
    stats = {
        "Videos scraped": 0,
        "Transcripts fetched": 0,
        "Comments collected": 0,
        "Errors": 0,
        "Output directory": str(Path(config.OUTPUT_DIR).resolve()),
    }

    # ── Scrape loop with progress bar ────────────────────────────────────
    with Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Scraping …", total=len(urls))

        for url in urls:
            progress.update(task, description=f"[bold blue]{url[:60]}…")

            try:
                if args.transcript_only:
                    vid = extract_video_id(url)
                    if not vid:
                        console.print(f"[red]  ✗ Invalid video URL: {url}[/]")
                        stats["Errors"] += 1
                        progress.advance(task)
                        continue
                    from scraper import TranscriptScraper

                    data = TranscriptScraper(vid).fetch()
                    name = f"transcript_{vid}"
                    export_data(data, name)
                    stats["Videos scraped"] += 1
                    if data.get("segment_count", 0) > 0:
                        stats["Transcripts fetched"] += 1
                    console.print(
                        f"  [green]✓[/] {vid}  "
                        f"({data.get('segment_count', 0)} segments, "
                        f"{data.get('word_count', 0)} words)"
                    )
                else:
                    result = scraper.scrape_url(
                        url,
                        include_transcript=True,
                        include_comments=not args.no_comments,
                        include_metadata=True,
                        include_channel=not args.no_channel,
                    )

                    # Playlist returns a list
                    if isinstance(result, list):
                        playlist_name = sanitise_filename(f"playlist_{url[-12:]}")
                        export_data(result, playlist_name, sub="playlists")
                        for r in result:
                            stats["Videos scraped"] += 1
                            if r.get("transcript", {}).get("segment_count", 0) > 0:
                                stats["Transcripts fetched"] += 1
                            stats["Comments collected"] += r.get("comment_count", 0)
                        console.print(
                            f"  [green]✓[/] Playlist ({len(result)} videos)"
                        )
                    else:
                        vid = result["video_id"]
                        title = result.get("metadata", {}).get("title", vid)
                        safe_name = sanitise_filename(f"{vid}_{title}")
                        export_data(result, safe_name, sub="videos")

                        stats["Videos scraped"] += 1
                        if result.get("transcript", {}).get("segment_count", 0) > 0:
                            stats["Transcripts fetched"] += 1
                        stats["Comments collected"] += result.get("comment_count", 0)

                        console.print(
                            f"  [green]✓[/] {title[:50]}  "
                            f"({result.get('comment_count', 0)} comments)"
                        )

            except Exception as exc:
                console.print(f"  [red]✗ Error processing {url}: {exc}[/]")
                stats["Errors"] += 1

            progress.advance(task)
            time.sleep(config.REQUEST_DELAY)

    print_summary(stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
