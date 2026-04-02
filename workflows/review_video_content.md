# Workflow: Review YouTube Video Content

## Objective
Ingest a YouTube video's transcript and metadata into the RAG database so its content can be queried alongside asset register and ISO documents.

## Prerequisites
- Python dependencies installed (see below)
- `data/assets.db` exists (created automatically on first run)
- Internet access to reach YouTube

## Install Dependencies
```bash
pip install youtube-transcript-api yt-dlp
```

> **Note:** `yt-dlp` is optional but recommended — it fetches richer metadata (title, channel, description, duration). If absent, the tool falls back to YouTube's public oEmbed endpoint for title and channel only.

> **API version note:** This tool targets `youtube-transcript-api>=1.0.0` which uses instance methods (`YouTubeTranscriptApi().fetch()`). Earlier versions (0.x) used class methods. Pin to `>=1.0.0` to avoid breakage.

> **Network requirement:** The tool makes outbound requests to `youtube.com`. It will not work in sandboxed or proxy-restricted environments that block YouTube. Run it from your local machine or a server with open internet access.

## Required Inputs
| Input | Where it comes from |
|---|---|
| YouTube URL | Provided by user (e.g. `https://youtu.be/E-1Lmyv6Cjo`) |
| `data/assets.db` | Auto-created SQLite database |

## Running the Tool

### Basic (English transcript, default chunk size)
```bash
python tools/ingest_youtube.py --url "https://youtu.be/E-1Lmyv6Cjo"
```

### With JSON export for inspection
```bash
python tools/ingest_youtube.py \
    --url "https://youtu.be/E-1Lmyv6Cjo" \
    --output data/.tmp/transcript_E-1Lmyv6Cjo.json
```

### Custom chunking
```bash
python tools/ingest_youtube.py \
    --url "https://youtu.be/E-1Lmyv6Cjo" \
    --chunk-size 300 \
    --overlap 30
```

### Non-English video
```bash
python tools/ingest_youtube.py \
    --url "https://youtu.be/XXXXXXXXXXX" \
    --lang fr fr-FR
```

## What the Tool Does
1. **Extracts video ID** from any standard YouTube URL format
2. **Fetches metadata** — title, channel, description (yt-dlp preferred, oEmbed fallback)
3. **Downloads transcript** via `youtube_transcript_api` — no API key required
4. **Chunks the transcript** into overlapping word-count windows (default: 500 words, 50-word overlap)
5. **Stores chunks in SQLite** — `video_chunks` table in `data/assets.db`
6. **Optionally saves JSON** to `data/.tmp/` for inspection

## Expected Outputs
- **`data/assets.db` → `video_chunks` table**: Populated with chunk rows
- **`data/.tmp/<name>.json`** *(optional)*: Full transcript + metadata as JSON

### Table schema: `video_chunks`
| Column | Description |
|---|---|
| `video_id` | YouTube video ID |
| `url` | Full YouTube URL |
| `title` | Video title |
| `channel` | Channel / uploader name |
| `description` | First 2000 chars of video description |
| `chunk_index` | Zero-based chunk number |
| `start_time` | Seconds into video where chunk begins |
| `end_time` | Seconds into video where chunk ends |
| `text` | Chunk transcript text |
| `ingested_at` | UTC timestamp of ingestion |

## Querying Ingested Content
After ingestion, video chunks are available in `data/assets.db`. Query them directly:

```sql
-- Full-text search across all ingested videos
SELECT title, chunk_index, start_time, text
FROM video_chunks
WHERE text LIKE '%your keyword%'
ORDER BY video_id, chunk_index;

-- List all ingested videos
SELECT video_id, title, channel, COUNT(*) AS chunks, MAX(ingested_at) AS ingested_at
FROM video_chunks
GROUP BY video_id;
```

Or integrate with the Gemini query engine by adding `video_chunks` as a retrievable source in `tools/gemini_query_engine.py`.

## Edge Cases

### No transcript available
**Symptom**: `RuntimeError: No transcript available for video ...`
**Cause**: Video owner has disabled transcripts, or video is private/age-restricted.
**Resolution**:
- Check if the video is publicly accessible
- Try with `--lang` to specify alternative language codes
- If the video has auto-generated captions, they are fetched automatically

### yt-dlp metadata failure
**Symptom**: Warning `yt-dlp metadata fetch failed` — tool continues with oEmbed fallback.
**Resolution**: Acceptable degradation. To get full metadata, ensure `yt-dlp` is up to date:
```bash
pip install --upgrade yt-dlp
```

### Transcript language mismatch
**Symptom**: Wrong language fetched or `NoTranscriptFound`
**Resolution**: Use `--lang` to specify correct language codes:
```bash
python tools/ingest_youtube.py --url "..." --lang es es-419
```

### Re-ingesting the same video
The tool **deletes existing rows** for a video before re-inserting, so re-running with different chunk sizes is safe. No duplicates are created.

### Rate limiting
`youtube_transcript_api` makes unauthenticated requests. If you ingest many videos in quick succession, YouTube may return 429 errors. Add a short sleep between calls when batch-ingesting.

## Performance Notes
- Single video: 5–30 seconds depending on transcript length and metadata method
- Transcript fetch is network-bound, chunking is CPU-bound (fast)
- 500-word chunks with 50-word overlap produces ~1 chunk per ~30 seconds of speech

## Updating This Workflow
When you discover new edge cases, rate limit patterns, or better chunking strategies, update this file. Treat it as the living specification for video content ingestion.
