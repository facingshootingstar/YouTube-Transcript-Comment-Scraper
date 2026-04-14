"""
scraper.py — Core scraping engine for YouTube Transcript + Comment Scraper.

Three independent scrapers united under `YouTubeScraper`:
  1. TranscriptScraper  — captions / subtitles via youtube-transcript-api
  2. CommentScraper     — comments, replies, likes via YouTube Data API v3
  3. MetadataScraper    — video stats, channel info, playlist resolution

All public methods return plain dicts / lists ready for serialisation.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Generator

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import (
    NoTranscriptFound,
    TranscriptsDisabled,
    VideoUnavailable,
)

import config
from utils.helpers import (
    clean_text,
    extract_playlist_id,
    extract_video_id,
    format_duration,
    iso_now,
    retry_on_exception,
    seconds_to_timestamp,
)

logger = logging.getLogger("yt_scraper.engine")


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Transcript Scraper
# ═══════════════════════════════════════════════════════════════════════════════

class TranscriptScraper:
    """Fetch transcripts / captions for a single video."""

    def __init__(self, video_id: str) -> None:
        self.video_id = video_id

    # ── public ────────────────────────────────────────────────────────────
    def fetch(self) -> dict[str, Any]:
        """
        Return structured transcript data:
        {
            "video_id": "...",
            "language": "en",
            "is_generated": true,
            "segments": [ { "start": 0.0, "duration": 2.4, "text": "..." }, … ],
            "full_text": "concatenated plain text",
            "fetched_at": "ISO-8601"
        }
        """
        try:
            transcript_list = YouTubeTranscriptApi.list_transcripts(self.video_id)
        except (TranscriptsDisabled, VideoUnavailable) as exc:
            logger.warning("Transcript unavailable for %s: %s", self.video_id, exc)
            return self._empty("unavailable", str(exc))

        # Try preferred languages first, fall back to auto-generated
        transcript = None
        for lang in config.TRANSCRIPT_LANGS:
            try:
                transcript = transcript_list.find_transcript([lang])
                break
            except NoTranscriptFound:
                continue

        if transcript is None:
            try:
                transcript = transcript_list.find_generated_transcript(
                    config.TRANSCRIPT_LANGS
                )
            except NoTranscriptFound:
                # Last resort: grab whatever is available
                try:
                    transcript = next(iter(transcript_list))
                except StopIteration:
                    return self._empty("no_transcript_found")

        segments = transcript.fetch()
        full_text = " ".join(clean_text(s.get("text", "")) for s in segments)

        return {
            "video_id": self.video_id,
            "language": transcript.language_code,
            "is_generated": transcript.is_generated,
            "segment_count": len(segments),
            "segments": [
                {
                    "start": round(s["start"], 3),
                    "duration": round(s["duration"], 3),
                    "timestamp": seconds_to_timestamp(s["start"]),
                    "text": clean_text(s.get("text", "")),
                }
                for s in segments
            ],
            "full_text": full_text,
            "word_count": len(full_text.split()),
            "fetched_at": iso_now(),
        }

    def list_available_languages(self) -> list[dict]:
        """Return metadata for every available transcript language."""
        try:
            tl = YouTubeTranscriptApi.list_transcripts(self.video_id)
            return [
                {
                    "language": t.language,
                    "language_code": t.language_code,
                    "is_generated": t.is_generated,
                    "is_translatable": t.is_translatable,
                }
                for t in tl
            ]
        except Exception as exc:
            logger.warning("Cannot list languages for %s: %s", self.video_id, exc)
            return []

    # ── private ───────────────────────────────────────────────────────────
    def _empty(self, reason: str, detail: str = "") -> dict:
        return {
            "video_id": self.video_id,
            "language": None,
            "is_generated": None,
            "segment_count": 0,
            "segments": [],
            "full_text": "",
            "word_count": 0,
            "error": reason,
            "error_detail": detail,
            "fetched_at": iso_now(),
        }


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Comment Scraper (YouTube Data API v3)
# ═══════════════════════════════════════════════════════════════════════════════

class CommentScraper:
    """
    Paginate through commentThreads and their replies.
    Requires a valid YOUTUBE_API_KEY.
    """

    def __init__(self, youtube_service) -> None:
        self.yt = youtube_service

    # ── public ────────────────────────────────────────────────────────────
    def fetch_comments(self, video_id: str) -> list[dict]:
        """Return all top-level comments + nested replies for *video_id*."""
        comments: list[dict] = []
        collected = 0

        for thread in self._iter_threads(video_id):
            top = thread["snippet"]["topLevelComment"]
            top_data = self._parse_comment(top, is_reply=False)
            comments.append(top_data)
            collected += 1

            # Fetch replies if they exist
            reply_count = thread["snippet"].get("totalReplyCount", 0)
            if reply_count > 0:
                replies = self._fetch_replies(
                    thread["id"], max_results=config.MAX_REPLIES
                )
                for r in replies:
                    reply_data = self._parse_comment(r, is_reply=True)
                    reply_data["parent_id"] = top["id"]
                    comments.append(reply_data)
                    collected += 1

            if 0 < config.MAX_COMMENTS <= collected:
                logger.info(
                    "Reached MAX_COMMENTS (%d) for %s", config.MAX_COMMENTS, video_id
                )
                break

            time.sleep(config.REQUEST_DELAY)

        logger.info("Fetched %d comments for %s", len(comments), video_id)
        return comments

    # ── private ───────────────────────────────────────────────────────────
    @retry_on_exception(exceptions=(HttpError,))
    def _iter_threads(self, video_id: str) -> Generator[dict, None, None]:
        """Paginate through commentThread resources."""
        next_page: str | None = None
        while True:
            req = self.yt.commentThreads().list(
                part="snippet,replies",
                videoId=video_id,
                maxResults=100,
                order=config.COMMENT_SORT,
                textFormat="plainText",
                pageToken=next_page,
            )
            resp = req.execute()
            yield from resp.get("items", [])
            next_page = resp.get("nextPageToken")
            if not next_page:
                break

    @retry_on_exception(exceptions=(HttpError,))
    def _fetch_replies(self, thread_id: str, max_results: int = 50) -> list[dict]:
        """Fetch replies for a single comment thread."""
        replies: list[dict] = []
        next_page: str | None = None
        while len(replies) < max_results:
            req = self.yt.comments().list(
                part="snippet",
                parentId=thread_id,
                maxResults=min(100, max_results - len(replies)),
                textFormat="plainText",
                pageToken=next_page,
            )
            resp = req.execute()
            replies.extend(resp.get("items", []))
            next_page = resp.get("nextPageToken")
            if not next_page:
                break
            time.sleep(config.REQUEST_DELAY)
        return replies

    @staticmethod
    def _parse_comment(item: dict, *, is_reply: bool) -> dict:
        """Normalise a comment resource into a flat dict."""
        snip = item["snippet"]
        # Replies have their snippet one level deeper
        if "topLevelComment" not in str(item.get("kind", "")):
            snip = item.get("snippet", snip)

        return {
            "comment_id": item["id"],
            "author": snip.get("authorDisplayName", ""),
            "author_channel_id": (
                snip.get("authorChannelId", {}).get("value", "")
            ),
            "text": clean_text(snip.get("textDisplay", "")),
            "like_count": snip.get("likeCount", 0),
            "published_at": snip.get("publishedAt", ""),
            "updated_at": snip.get("updatedAt", ""),
            "is_reply": is_reply,
            "parent_id": None,
        }


# ═══════════════════════════════════════════════════════════════════════════════
# 3. Metadata / Channel / Playlist Scraper
# ═══════════════════════════════════════════════════════════════════════════════

class MetadataScraper:
    """Fetch video metadata, channel info, and resolve playlists."""

    def __init__(self, youtube_service) -> None:
        self.yt = youtube_service

    # ── Video Metadata ────────────────────────────────────────────────────
    @retry_on_exception(exceptions=(HttpError,))
    def fetch_video_metadata(self, video_id: str) -> dict:
        """Return rich metadata for a single video."""
        resp = (
            self.yt.videos()
            .list(
                part="snippet,contentDetails,statistics,topicDetails",
                id=video_id,
            )
            .execute()
        )
        items = resp.get("items", [])
        if not items:
            logger.warning("Video %s not found via API", video_id)
            return {"video_id": video_id, "error": "not_found"}

        v = items[0]
        snip = v["snippet"]
        stats = v.get("statistics", {})
        content = v.get("contentDetails", {})

        return {
            "video_id": video_id,
            "title": snip.get("title", ""),
            "description": snip.get("description", ""),
            "channel_id": snip.get("channelId", ""),
            "channel_title": snip.get("channelTitle", ""),
            "published_at": snip.get("publishedAt", ""),
            "tags": snip.get("tags", []),
            "category_id": snip.get("categoryId", ""),
            "duration": format_duration(content.get("duration", "")),
            "duration_raw": content.get("duration", ""),
            "view_count": int(stats.get("viewCount", 0)),
            "like_count": int(stats.get("likeCount", 0)),
            "comment_count": int(stats.get("commentCount", 0)),
            "thumbnail_url": snip.get("thumbnails", {})
            .get("maxres", snip.get("thumbnails", {}).get("high", {}))
            .get("url", ""),
            "topics": v.get("topicDetails", {}).get("topicCategories", []),
            "fetched_at": iso_now(),
        }

    # ── Channel Info ──────────────────────────────────────────────────────
    @retry_on_exception(exceptions=(HttpError,))
    def fetch_channel_info(self, channel_id: str) -> dict:
        """Return channel-level information."""
        resp = (
            self.yt.channels()
            .list(
                part="snippet,statistics,brandingSettings",
                id=channel_id,
            )
            .execute()
        )
        items = resp.get("items", [])
        if not items:
            return {"channel_id": channel_id, "error": "not_found"}

        ch = items[0]
        snip = ch["snippet"]
        stats = ch.get("statistics", {})

        return {
            "channel_id": channel_id,
            "title": snip.get("title", ""),
            "description": snip.get("description", ""),
            "custom_url": snip.get("customUrl", ""),
            "published_at": snip.get("publishedAt", ""),
            "country": snip.get("country", ""),
            "subscriber_count": int(stats.get("subscriberCount", 0)),
            "video_count": int(stats.get("videoCount", 0)),
            "view_count": int(stats.get("viewCount", 0)),
            "thumbnail_url": snip.get("thumbnails", {})
            .get("high", {})
            .get("url", ""),
            "keywords": ch.get("brandingSettings", {})
            .get("channel", {})
            .get("keywords", ""),
            "fetched_at": iso_now(),
        }

    # ── Playlist Resolution ──────────────────────────────────────────────
    @retry_on_exception(exceptions=(HttpError,))
    def resolve_playlist(self, playlist_id: str) -> list[str]:
        """Return an ordered list of video IDs in the playlist."""
        video_ids: list[str] = []
        next_page: str | None = None
        while True:
            resp = (
                self.yt.playlistItems()
                .list(
                    part="contentDetails",
                    playlistId=playlist_id,
                    maxResults=50,
                    pageToken=next_page,
                )
                .execute()
            )
            for item in resp.get("items", []):
                vid = item["contentDetails"].get("videoId")
                if vid:
                    video_ids.append(vid)
            next_page = resp.get("nextPageToken")
            if not next_page:
                break
            time.sleep(config.REQUEST_DELAY)
        logger.info("Resolved playlist %s → %d videos", playlist_id, len(video_ids))
        return video_ids


# ═══════════════════════════════════════════════════════════════════════════════
# 4. Unified Orchestrator
# ═══════════════════════════════════════════════════════════════════════════════

class YouTubeScraper:
    """
    High-level façade combining transcript, comment, and metadata scrapers.
    Instantiate once and call `scrape_video()` or `scrape_playlist()`.
    """

    def __init__(self) -> None:
        self._yt_service = None
        if config.YOUTUBE_API_KEY:
            self._yt_service = build(
                "youtube", "v3", developerKey=config.YOUTUBE_API_KEY
            )
            logger.info("YouTube Data API v3 service initialised")
        else:
            logger.warning(
                "No API key — comment/metadata scraping disabled; "
                "transcript-only mode active."
            )

        self.comments = CommentScraper(self._yt_service) if self._yt_service else None
        self.metadata = MetadataScraper(self._yt_service) if self._yt_service else None

    # ── Single Video ─────────────────────────────────────────────────────
    def scrape_video(
        self,
        video_id: str,
        *,
        include_transcript: bool = True,
        include_comments: bool = True,
        include_metadata: bool = True,
        include_channel: bool = True,
    ) -> dict[str, Any]:
        """Scrape every requested facet for one video, return combined dict."""
        result: dict[str, Any] = {"video_id": video_id, "scraped_at": iso_now()}

        # Transcript (always works without API key)
        if include_transcript:
            result["transcript"] = TranscriptScraper(video_id).fetch()

        # Metadata
        if include_metadata and self.metadata:
            meta = self.metadata.fetch_video_metadata(video_id)
            result["metadata"] = meta

            # Channel info (uses channel_id from metadata)
            if include_channel and meta.get("channel_id"):
                result["channel"] = self.metadata.fetch_channel_info(
                    meta["channel_id"]
                )

        # Comments
        if include_comments and self.comments:
            try:
                result["comments"] = self.comments.fetch_comments(video_id)
                result["comment_count"] = len(result["comments"])
            except HttpError as exc:
                logger.error("Comment fetch failed for %s: %s", video_id, exc)
                result["comments"] = []
                result["comment_count"] = 0
                result["comment_error"] = str(exc)

        return result

    # ── Playlist ─────────────────────────────────────────────────────────
    def scrape_playlist(
        self,
        playlist_id: str,
        **kwargs,
    ) -> list[dict[str, Any]]:
        """Resolve a playlist and scrape each video."""
        if not self.metadata:
            logger.error("Cannot resolve playlist without an API key.")
            return []
        video_ids = self.metadata.resolve_playlist(playlist_id)
        results: list[dict[str, Any]] = []
        for idx, vid in enumerate(video_ids, 1):
            logger.info("Playlist %s — video %d/%d: %s", playlist_id, idx, len(video_ids), vid)
            results.append(self.scrape_video(vid, **kwargs))
            time.sleep(config.REQUEST_DELAY)
        return results

    # ── Convenience: auto-detect URL type ────────────────────────────────
    def scrape_url(self, url: str, **kwargs) -> dict | list:
        """Auto-detect whether *url* is a single video or playlist and scrape."""
        playlist_id = extract_playlist_id(url)
        if playlist_id:
            return self.scrape_playlist(playlist_id, **kwargs)

        video_id = extract_video_id(url)
        if video_id:
            return self.scrape_video(video_id, **kwargs)

        raise ValueError(f"Could not extract a video or playlist ID from: {url}")
