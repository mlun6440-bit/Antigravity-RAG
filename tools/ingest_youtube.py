#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YouTube Video Ingestion Tool

Fetches transcript and metadata from a YouTube video, chunks the transcript,
and stores everything in SQLite (data/assets.db) under the `video_chunks` table
for downstream RAG queries via the Gemini query engine.

Dependencies:
    pip install youtube-transcript-api yt-dlp

Run:
    python tools/ingest_youtube.py --url "https://youtu.be/E-1Lmyv6Cjo"
    python tools/ingest_youtube.py --url "https://youtu.be/E-1Lmyv6Cjo" --chunk-size 500 --overlap 50
    python tools/ingest_youtube.py --url "https://youtu.be/E-1Lmyv6Cjo" --output data/.tmp/transcript.json
"""

import sys
import os
import re
import json
import argparse
import logging
import sqlite3
from pathlib import Path
from typing import Optional

# Allow running from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

DEFAULT_DB = "data/assets.db"
DEFAULT_CHUNK_SIZE = 500   # words per chunk
DEFAULT_OVERLAP = 50       # words of overlap between chunks


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def extract_video_id(url: str) -> str:
    """Parse a YouTube URL and return the video ID."""
    patterns = [
        r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})",
        r"(?:embed/)([A-Za-z0-9_-]{11})",
        r"^([A-Za-z0-9_-]{11})$",
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    raise ValueError(f"Could not extract video ID from URL: {url}")


def fetch_metadata(video_id: str) -> dict:
    """
    Fetch video metadata (title, channel, description, duration).
    Uses yt-dlp if available, falls back to a lightweight oEmbed call.
    """
    metadata = {
        "video_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": "",
        "channel": "",
        "description": "",
        "duration_seconds": 0,
    }

    # Try yt-dlp first (richest metadata, no API key required)
    try:
        import yt_dlp  # type: ignore

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": False,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(metadata["url"], download=False)
            metadata["title"] = info.get("title", "")
            metadata["channel"] = info.get("uploader", info.get("channel", ""))
            metadata["description"] = info.get("description", "")[:2000]
            metadata["duration_seconds"] = info.get("duration", 0)
        logger.info(f"Metadata fetched via yt-dlp: {metadata['title']}")
        return metadata
    except ImportError:
        logger.warning("yt-dlp not installed — skipping rich metadata. Run: pip install yt-dlp")
    except Exception as e:
        logger.warning(f"yt-dlp metadata fetch failed: {e}")

    # Fallback: YouTube oEmbed (title + channel only, no auth required)
    try:
        import urllib.request
        oembed_url = (
            f"https://www.youtube.com/oembed"
            f"?url=https://www.youtube.com/watch?v={video_id}&format=json"
        )
        with urllib.request.urlopen(oembed_url, timeout=10) as resp:
            data = json.loads(resp.read())
        metadata["title"] = data.get("title", "")
        metadata["channel"] = data.get("author_name", "")
        logger.info(f"Metadata fetched via oEmbed: {metadata['title']}")
    except Exception as e:
        logger.warning(f"oEmbed fallback failed: {e}. Metadata will be empty.")

    return metadata


def fetch_transcript(video_id: str, languages: list[str] | None = None) -> list[dict]:
    """
    Fetch the transcript for a YouTube video using youtube_transcript_api v1.x.

    v1.x changed from class methods to instance methods:
        YouTubeTranscriptApi().fetch(video_id, languages=[...])
        YouTubeTranscriptApi().list(video_id)

    Returns a list of {text, start, duration} dicts sorted by start time.
    Raises RuntimeError if no transcript is available.
    """
    try:
        from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore
    except ImportError:
        raise RuntimeError(
            "youtube_transcript_api not installed. Run: pip install youtube-transcript-api"
        )

    api = YouTubeTranscriptApi()
    langs = languages or ["en", "en-US", "en-GB"]

    # Primary: fetch preferred languages
    try:
        fetched = api.fetch(video_id, languages=langs)
        segments = [
            {"text": s.text, "start": s.start, "duration": s.duration}
            for s in fetched
        ]
        logger.info(f"Fetched {len(segments)} transcript segments")
        return segments
    except Exception as primary_err:
        logger.warning(f"Preferred language fetch failed ({primary_err}), trying any available transcript...")

    # Fallback: pick the first available transcript
    try:
        transcript_list = api.list(video_id)
        for t in transcript_list:
            try:
                fetched = t.fetch()
                segments = [
                    {"text": s.text, "start": s.start, "duration": s.duration}
                    for s in fetched
                ]
                logger.info(
                    f"Fetched {len(segments)} segments from fallback transcript "
                    f"(lang={t.language_code}, generated={t.is_generated})"
                )
                return segments
            except Exception:
                continue
    except Exception as list_err:
        raise RuntimeError(
            f"Failed to fetch transcript for {video_id}: {primary_err} / {list_err}"
        )

    raise RuntimeError(f"No usable transcript found for video {video_id}")


def chunk_transcript(
    segments: list[dict],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_OVERLAP,
) -> list[dict]:
    """
    Merge transcript segments into overlapping word-count chunks.

    Each chunk has:
        text         - chunk text
        start_time   - start timestamp (seconds) of the first segment in chunk
        end_time     - end timestamp of the last segment in chunk
        chunk_index  - zero-based chunk number
    """
    # Build a flat list of (word, start_time, end_time) tuples
    words = []
    for seg in segments:
        seg_start = seg.get("start", 0)
        seg_end = seg_start + seg.get("duration", 0)
        for word in seg["text"].split():
            words.append((word, seg_start, seg_end))

    chunks = []
    step = chunk_size - overlap
    i = 0
    while i < len(words):
        window = words[i : i + chunk_size]
        text = " ".join(w[0] for w in window)
        start_time = window[0][1]
        end_time = window[-1][2]
        chunks.append(
            {
                "text": text,
                "start_time": round(start_time, 2),
                "end_time": round(end_time, 2),
                "chunk_index": len(chunks),
            }
        )
        if i + chunk_size >= len(words):
            break
        i += step

    logger.info(
        f"Created {len(chunks)} chunks "
        f"(chunk_size={chunk_size} words, overlap={overlap} words)"
    )
    return chunks


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS video_chunks (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id        TEXT NOT NULL,
            url             TEXT,
            title           TEXT,
            channel         TEXT,
            description     TEXT,
            chunk_index     INTEGER,
            start_time      REAL,
            end_time        REAL,
            text            TEXT,
            ingested_at     TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_video_chunks_video_id ON video_chunks(video_id)"
    )
    conn.commit()


def save_to_db(
    db_path: str,
    metadata: dict,
    chunks: list[dict],
) -> int:
    """
    Upsert video chunks into `video_chunks` table.
    Deletes existing rows for the same video_id before inserting.
    Returns number of rows inserted.
    """
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        _ensure_table(conn)

        # Remove stale data for this video
        conn.execute(
            "DELETE FROM video_chunks WHERE video_id = ?", (metadata["video_id"],)
        )

        rows = [
            (
                metadata["video_id"],
                metadata["url"],
                metadata["title"],
                metadata["channel"],
                metadata["description"],
                chunk["chunk_index"],
                chunk["start_time"],
                chunk["end_time"],
                chunk["text"],
            )
            for chunk in chunks
        ]
        conn.executemany(
            """
            INSERT INTO video_chunks
                (video_id, url, title, channel, description,
                 chunk_index, start_time, end_time, text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
        logger.info(f"Saved {len(rows)} chunks to {db_path} (table: video_chunks)")
        return len(rows)
    finally:
        conn.close()


def save_to_json(output_path: str, metadata: dict, chunks: list[dict]) -> None:
    """Persist transcript data as a JSON file for inspection or downstream use."""
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    payload = {"metadata": metadata, "chunks": chunks}
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    logger.info(f"Transcript JSON saved to {output_path}")


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def ingest(
    url: str,
    db_path: str = DEFAULT_DB,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_OVERLAP,
    output_json: Optional[str] = None,
    languages: Optional[list] = None,
) -> dict:
    """
    Full ingestion pipeline for a YouTube video.

    1. Extract video ID
    2. Fetch metadata (yt-dlp → oEmbed fallback)
    3. Fetch transcript (youtube_transcript_api)
    4. Chunk transcript
    5. Save to SQLite (and optionally JSON)

    Returns a summary dict.
    """
    logger.info(f"Starting ingestion for: {url}")

    video_id = extract_video_id(url)
    logger.info(f"Video ID: {video_id}")

    metadata = fetch_metadata(video_id)
    segments = fetch_transcript(video_id, languages=languages)
    chunks = chunk_transcript(segments, chunk_size=chunk_size, overlap=overlap)

    rows_inserted = save_to_db(db_path, metadata, chunks)

    if output_json:
        save_to_json(output_json, metadata, chunks)

    summary = {
        "video_id": video_id,
        "title": metadata["title"],
        "channel": metadata["channel"],
        "transcript_segments": len(segments),
        "chunks_stored": rows_inserted,
        "db_path": db_path,
    }

    logger.info("=" * 60)
    logger.info("Ingestion Complete")
    for k, v in summary.items():
        logger.info(f"  {k}: {v}")
    logger.info("=" * 60)

    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Ingest a YouTube video transcript into the RAG database"
    )
    parser.add_argument(
        "--url", required=True, help="YouTube video URL or video ID"
    )
    parser.add_argument(
        "--db", default=DEFAULT_DB, help="Path to SQLite database"
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help="Target words per chunk (default: 500)",
    )
    parser.add_argument(
        "--overlap",
        type=int,
        default=DEFAULT_OVERLAP,
        help="Word overlap between adjacent chunks (default: 50)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional path to save transcript JSON (e.g. data/.tmp/transcript.json)",
    )
    parser.add_argument(
        "--lang",
        nargs="+",
        default=None,
        help="Preferred transcript language codes (e.g. --lang en en-US). Defaults to English.",
    )
    args = parser.parse_args()

    result = ingest(
        url=args.url,
        db_path=args.db,
        chunk_size=args.chunk_size,
        overlap=args.overlap,
        output_json=args.output,
        languages=args.lang,
    )
    sys.exit(0)
