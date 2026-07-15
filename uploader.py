#!/usr/bin/env python3
"""
uploader.py — The Last Signal Pipeline
Uploads Shorts only to YouTube as private/scheduled.

Reads episode context from EP##_TheLastSignal.xlsx → SEO sheet.
Generates a unique YouTube SEO title + 3 hashtags per Short via Gemini 2.5 Flash Lite.
Tracks uploaded Shorts in upload_tracker.json — skips already-uploaded files on re-run.

Usage:
    python uploader.py --episode 9                   # upload 5 random pending shorts
    python uploader.py --episode 9 --dry-run         # print metadata, no upload
    python uploader.py --episode 9 --reset-tracker   # wipe tracker and re-upload all
    python uploader.py --episode 9 --batch 10        # upload 10 random pending shorts

Folder structure expected (run from Last Signal/ root):
    Last Signal/
    ├── EP09_TheLastSignal.xlsx
    ├── client_secret.json
    ├── uploader.py
    ├── shorts/
    │   ├── short_scene_01.mp4
    │   ├── short_scene_02.mp4
    │   └── ...
    └── pipeline/
        └── tokens/
            └── token.json   ← cached after first OAuth login

Install:
    pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib openpyxl google-generativeai

First-time OAuth:
    Run once — browser will open for Google login.
    Token is cached in pipeline/tokens/token.json and reused automatically.

Scopes required:
    https://www.googleapis.com/auth/youtube.upload
    https://www.googleapis.com/auth/youtube
"""

import os
import sys
import glob
import re
import json
import time
import random
import argparse
from pathlib import Path
from datetime import datetime, timedelta, timezone

import openpyxl
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request

# ── Config ─────────────────────────────────────────────────────────────────────

SCOPES          = ["https://www.googleapis.com/auth/youtube.upload",
                   "https://www.googleapis.com/auth/youtube"]
TOKEN_DIR       = Path("pipeline/tokens")
TOKEN_PATH      = TOKEN_DIR / "token.json"
CLIENT_SECRET   = Path("client_secret.json")   # sits at root alongside uploader.py
TRACKER_FILE    = Path("upload_tracker.json")  # persists across runs

# ── OPENROUTER CONFIG ─────────────────────────────────────────────────────────
# Set OPENROUTER_API_KEY in your environment:
#   Windows: setx OPENROUTER_API_KEY "sk-or-..."   (permanent, restart terminal after)
#   or per session: set OPENROUTER_API_KEY=sk-or-...
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OPENROUTER_MODEL   = "google/gemini-2.5-flash-lite"
OPENROUTER_URL     = "https://openrouter.ai/api/v1/chat/completions"

# Shorts scheduling: Mon–Fri, 6:00 AM IST
IST             = timezone(timedelta(hours=5, minutes=30))
DEFAULT_CATEGORY = "22"   # People & Blogs (best for Shorts)
TITLE_LIMIT     = 100

# ── Tracker ────────────────────────────────────────────────────────────────────

def load_tracker():
    """Load upload tracker from JSON. Returns dict: filename → {video_id, title, uploaded_at}"""
    if TRACKER_FILE.exists():
        with open(TRACKER_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_tracker(tracker):
    """Persist tracker to JSON."""
    with open(TRACKER_FILE, "w", encoding="utf-8") as f:
        json.dump(tracker, f, indent=2, ensure_ascii=False)
    print(f"  💾  Tracker saved → {TRACKER_FILE}")


# ── OpenRouter SEO ─────────────────────────────────────────────────────────────

def generate_short_seo(episode_title: str, episode_description: str, scene_label: str) -> dict:
    """
    Call OpenRouter (gemini-2.5-flash-lite) to generate a YouTube Short title + 3 hashtags.
    Uses the standard requests library — no extra SDK needed.
    Returns dict with keys: title, hashtags (list of 3 strings).
    Falls back to a simple formatted title if the API call fails.
    """
    import requests as req

    if not OPENROUTER_API_KEY:
        print("  ⚠️   OPENROUTER_API_KEY not set — using fallback title")
        return _fallback_seo(episode_title, scene_label)

    prompt = f"""You are a YouTube Shorts SEO specialist for a survival horror channel called "The Last Signal".

Episode context:
Title: {episode_title}
Description: {episode_description[:300]}
Scene: {scene_label}

Generate a YouTube Shorts title and 3 hashtags for this short clip.

Rules:
- Title must be under 90 characters (leave room for " #Shorts" suffix)
- Title must use first-person voice ("I", "My", "We")
- Title must create curiosity or urgency — no generic titles
- Title must be specific to the scene label provided
- 3 hashtags only: 1 broad genre tag + 1 threat-specific + 1 story-specific
- Always include #thelastsignal as one of the 3 hashtags
- Respond ONLY with valid JSON, no markdown, no explanation

Format:
{{"title": "...", "hashtags": ["#tag1", "#tag2", "#tag3"]}}"""

    try:
        response = req.post(
            OPENROUTER_URL,
            headers={
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type":  "application/json",
            },
            json={
                "model":    OPENROUTER_MODEL,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=30
        )
        response.raise_for_status()

        raw = response.json()["choices"][0]["message"]["content"].strip()

        # Strip markdown code fences if model wraps response in ```json
        raw = re.sub(r"^```json\s*", "", raw)
        raw = re.sub(r"\s*```$",     "", raw)

        data = json.loads(raw)

        if "title" not in data or "hashtags" not in data:
            raise ValueError("Missing keys in OpenRouter response")

        hashtags = data["hashtags"][:3]
        print(f"  🤖  OpenRouter SEO → {data['title']}  |  {' '.join(hashtags)}")
        return {"title": data["title"], "hashtags": hashtags}

    except Exception as e:
        print(f"  ⚠️   OpenRouter SEO failed ({e}) — using fallback title")
        return _fallback_seo(episode_title, scene_label)


def _fallback_seo(episode_title: str, scene_label: str) -> dict:
    """Simple fallback when Gemini is unavailable."""
    title = f"{episode_title[:70]} | {scene_label}"
    return {
        "title": title,
        "hashtags": ["#survivalhorror", "#zombieoutbreak", "#thelastsignal"]
    }


def cap_tags_for_youtube(tags, max_chars=500, max_tag_len=100):
    """
    YouTube's snippet.tags accepts a list of strings, but the API enforces a 500-character
    CUMULATIVE budget across all tags combined (not a 500-item list limit) and rejects tags
    containing '<'/'>' or a leading '#' (hashtag symbols belong in title/description, not the
    raw tags array — LLM output sometimes leaks them here since tags/hashtags are generated
    side by side). Also drops anomalously long single "tags" (usually leaked instruction text
    rather than a real tag). Returns a cleaned, budget-fit list.
    """
    cleaned = []
    total = 0
    for tag in tags:
        t = tag.strip().strip("\"'“”‘’").lstrip("#").replace("<", "").replace(">", "").strip()
        if not t or len(t) > max_tag_len:
            continue
        added_len = len(t) + (1 if cleaned else 0)  # +1 for the joining comma
        if total + added_len > max_chars:
            break
        cleaned.append(t)
        total += added_len
    return cleaned


# ── Excel helpers ──────────────────────────────────────────────────────────────

def find_excel(episode_num=None):
    if episode_num:
        matches = glob.glob(f"EP{episode_num:02d}_TheLastSignal.xlsx")
    else:
        matches = glob.glob("EP*_TheLastSignal.xlsx")
    if not matches:
        sys.exit(
            "❌  No EP*_TheLastSignal.xlsx found.\n"
            "    Run from the Last Signal root folder."
        )
    return matches[0]


def get_ep_num(filename):
    m = re.search(r"EP(\d+)", Path(filename).name)
    return int(m.group(1)) if m else 1


def find_long_video(ep):
    """Look for the assembled long-form episode video (assemble_video.py's output)."""
    matches = glob.glob(f"{ep}_TheLastSignal_HD.mp4")
    return Path(matches[0]) if matches else None


def find_thumbnail(ep):
    """Look for the generated thumbnail (generate_thumbnail.py's output)."""
    matches = glob.glob(f"{ep}_Thumbnail.png")
    return Path(matches[0]) if matches else None


def load_seo_metadata(excel_path):
    """
    Read the SEO sheet from Excel.
    Returns dict: title, description, tags (list)
    """
    wb = openpyxl.load_workbook(excel_path)

    if "SEO" not in wb.sheetnames:
        sys.exit("❌  Sheet 'SEO' not found in Excel file.")

    ws = wb["SEO"]
    data = {}
    for row in ws.iter_rows(min_row=1, values_only=True):
        if row[0] and row[1]:
            data[str(row[0]).strip().lower()] = str(row[1]).strip()

    title = (
        data.get("recommended title")
        or data.get("recommended")
        or data.get("title")
        or data.get("seo title")
        or data.get("recommended_title")
        or ""
    )
    description = (
        data.get("description")
        or data.get("video description")
        or ""
    )
    tags_raw = (
        data.get("youtube tags (paste into tags box)")
        or data.get("tags")
        or data.get("keywords")
        or data.get("keyword list")
        or ""
    )
    hashtags_raw = data.get("hashtags") or ""
    hashtags = [f"#{h.lstrip('#').strip()}" for h in hashtags_raw.split() if h.strip()]

    tags = [t.strip() for t in tags_raw.replace("\n", ",").split(",") if t.strip()]
    for ht in hashtags:
        clean = ht.lstrip("#")
        if clean and clean not in tags:
            tags.append(clean)

    if len(title) > TITLE_LIMIT:
        print(f"⚠️   Title exceeds {TITLE_LIMIT} chars — truncating")
        title = title[:TITLE_LIMIT]

    return {
        "title":       title,
        "description": description,
        "tags":        cap_tags_for_youtube(tags),
        "hashtags":    hashtags,
    }


# ── Scheduling ─────────────────────────────────────────────────────────────────

# Batch slot rules (IST hours) — repeats indefinitely as more shorts are queued:
#   group 1 (5 weekdays) → 6:00 AM
#   group 2 (5 weekdays) → 8:00 PM
#   group 3 (5 weekdays) → 3:00 PM
#   group 4 (5 weekdays) → 6:00 AM   (cycle repeats)
#   ...
BATCH_SLOTS = [6, 20, 15]   # hours IST, cycled with % len(BATCH_SLOTS)


def get_last_scheduled_date(tracker):
    """Find the latest publish date across ALL previously scheduled shorts —
    any episode — so a new run's queue continues after it instead of
    restarting from 'tomorrow' and overlapping an already-scheduled date.
    Returns an IST datetime, or None if nothing has been scheduled yet."""
    latest = None
    for entry in tracker.values():
        sched = entry.get("schedule")
        if not sched:
            continue
        try:
            dt = datetime.fromisoformat(sched)
        except ValueError:
            continue
        if latest is None or dt > latest:
            latest = dt
    return latest


def get_shorts_schedule(count, global_position=0, start_after=None):
    """
    Assign each short the next available Mon–Fri IST slot. The calendar days
    always start filling in immediately after `start_after` (no artificial
    gap) — only the HOUR-of-day continues the rolling 5-per-batch cycle from
    wherever global_position left off, so a partially-used hour-batch (e.g.
    episode 9 only filled 3 of its 5 6:00 AM slots) gets its remaining slots
    used before advancing to the next hour.

    global_position: how many shorts have already been scheduled across ALL
        episodes ever — determines which hour-of-day this batch continues
        from (position // 5 selects the batch, cycling through BATCH_SLOTS).
    start_after: the latest already-scheduled date across any episode (from
        get_last_scheduled_date) — weekdays begin the day after this instead
        of the day after "now", so multiple episodes queue back-to-back
        without overlapping dates. Ignored if it's already in the past.
    """
    now = datetime.now(IST)
    anchor = start_after if (start_after and start_after > now) else now

    # Weekdays fill in immediately after the anchor — one per slot needed.
    weekdays = []
    day = anchor + timedelta(days=1)
    while len(weekdays) < count:
        if day.weekday() <= 4:
            weekdays.append(day)
        day += timedelta(days=1)

    # Shuffle within each contiguous group of 5 (shares an hour-of-day) so
    # the 5 shorts in that batch don't always land in strict weekday order.
    for g in range(0, len(weekdays), 5):
        group = weekdays[g:g + 5]
        random.shuffle(group)
        weekdays[g:g + 5] = group

    slots = []
    for i in range(count):
        pos  = global_position + i
        hour = BATCH_SLOTS[(pos // 5) % len(BATCH_SLOTS)]
        slot = weekdays[i].replace(hour=hour, minute=0, second=0, microsecond=0)
        slots.append(slot.isoformat())

    return slots


def get_next_friday_6pm(after=None):
    """Return the next upcoming Friday at 6:00 PM IST, strictly after `after`
    (defaults to now) — used to schedule the long-form episode video release,
    continuing after whichever long video was scheduled last (any episode)
    instead of overlapping it."""
    now = datetime.now(IST)
    anchor = after if (after and after > now) else now

    days_ahead = (4 - anchor.weekday()) % 7   # Friday = weekday 4
    candidate = anchor.replace(hour=18, minute=0, second=0, microsecond=0)
    if days_ahead == 0 and anchor >= candidate:
        days_ahead = 7   # already past this Friday's 6 PM slot — go to next week
    return (anchor + timedelta(days=days_ahead)).replace(hour=18, minute=0, second=0, microsecond=0)


# ── OAuth ──────────────────────────────────────────────────────────────────────

def authenticate():
    """
    Load cached OAuth token. Opens browser login on first run.
    Token cached at pipeline/tokens/token.json — reused automatically.
    """
    TOKEN_DIR.mkdir(parents=True, exist_ok=True)
    creds = None

    if TOKEN_PATH.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            print("🔄  Refreshing OAuth token...")
            creds.refresh(Request())
        else:
            if not CLIENT_SECRET.exists():
                sys.exit(
                    f"❌  client_secret.json not found at: {CLIENT_SECRET}\n"
                    f"    Download from Google Cloud Console → APIs & Services → Credentials.\n"
                    f"    Place it in the Last Signal root folder alongside uploader.py."
                )
            print("🌐  Opening browser for YouTube OAuth login...")
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
            creds = flow.run_local_server(port=0)

        with open(TOKEN_PATH, "w") as f:
            f.write(creds.to_json())
        print(f"✅  Token cached → {TOKEN_PATH}")

    return build("youtube", "v3", credentials=creds)


# ── Upload ─────────────────────────────────────────────────────────────────────

def upload_short(youtube, video_path, title, description, tags,
                 hashtags, publish_at=None, dry_run=False):
    """
    Upload a single Short to YouTube.
    Returns video_id string on success, None on failure.

    title      — Gemini-generated title (no #Shorts suffix yet)
    hashtags   — list of 3 strings from Gemini (e.g. ["#survivalhorror", ...])
    """
    # Append #Shorts to title
    if "#Shorts" not in title and "#shorts" not in title:
        short_title = (title[:90] + " #Shorts").strip()
    else:
        short_title = title

    # Append hashtags to description
    hashtag_line = " ".join(hashtags)
    full_description = description.rstrip() + f"\n\n{hashtag_line}"

    # Merge Gemini hashtags (stripped) into tags list
    merged_tags = list(tags)
    for ht in hashtags:
        clean = ht.lstrip("#")
        if clean not in merged_tags:
            merged_tags.append(clean)
    merged_tags = cap_tags_for_youtube(merged_tags)

    file_mb = Path(video_path).stat().st_size / 1_048_576

    print(f"\n  📱  {'[DRY RUN] ' if dry_run else ''}Uploading: {Path(video_path).name}  ({file_mb:.1f} MB)")
    print(f"       Title    : {short_title}")
    print(f"       Hashtags : {hashtag_line}")
    print(f"       Tags ({len(merged_tags)}, {sum(len(t) for t in merged_tags) + max(len(merged_tags)-1, 0)} chars): {merged_tags}")
    print(f"       Schedule : {publish_at if publish_at else 'private (unscheduled)'}")

    if dry_run:
        print(f"       [DRY RUN] — no upload made")
        return "dry_run_id"

    body = {
        "snippet": {
            "title":       short_title,
            "description": full_description,
            "tags":        merged_tags,
            "categoryId":  DEFAULT_CATEGORY,
        },
        "status": {
            "privacyStatus":           "private",
            "selfDeclaredMadeForKids": False,
        },
    }

    if publish_at:
        body["status"]["publishAt"] = publish_at

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/*",
        resumable=True,
        chunksize=5 * 1024 * 1024   # 5 MB chunks
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media
    )

    response = None
    attempt  = 0

    while response is None:
        attempt += 1
        try:
            status, response = request.next_chunk()
            if status:
                pct = int(status.progress() * 100)
                print(f"       Upload progress: {pct}%", end="\r")
        except Exception as e:
            print(f"\n  ⚠️   Upload error (attempt {attempt}): {e}")
            if attempt >= 3:
                print(f"  ❌  Upload failed after 3 attempts: {video_path}")
                return None
            time.sleep(5 * attempt)

    video_id = response.get("id")
    print(f"\n  ✅  Uploaded → https://youtu.be/{video_id}  (private/scheduled)")
    return video_id


def set_thumbnail(youtube, video_id, thumbnail_path):
    """
    Upload a custom thumbnail for an already-uploaded video via thumbnails().set().
    Requires the channel to be phone-verified — if it isn't, YouTube rejects this
    call with a clear error, so this is non-fatal: the video upload itself already
    succeeded, only the thumbnail step is skipped.
    """
    try:
        youtube.thumbnails().set(
            videoId=video_id,
            media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg")
        ).execute()
        print(f"  🖼️   Thumbnail set → {Path(thumbnail_path).name}")
        return True
    except Exception as e:
        print(f"  ⚠️   Could not set thumbnail: {e}")
        print(f"       (channel may need phone verification — set it manually in YouTube Studio instead)")
        return False


def upload_long_video(youtube, video_path, meta, tracker, thumbnail_path=None, dry_run=False):
    """
    Upload the long-form episode video, using the SEO sheet's own recommended
    title/description/tags/hashtags directly — unlike Shorts, no per-video SEO
    is regenerated since the sheet's SEO package was written for this exact video.
    If thumbnail_path is given, it's set on the video after a successful upload.

    Returns (video_id, publish_at) — video_id is None on failure.
    """
    hashtag_line = " ".join(meta["hashtags"])
    full_description = meta["description"].rstrip()
    if hashtag_line and hashtag_line not in full_description:
        full_description += f"\n\n{hashtag_line}"

    merged_tags = list(meta["tags"])
    for ht in meta["hashtags"]:
        clean = ht.lstrip("#")
        if clean not in merged_tags:
            merged_tags.append(clean)
    merged_tags = cap_tags_for_youtube(merged_tags)

    # Continue after whichever long video was scheduled last (any episode)
    # instead of always defaulting to "next Friday" and risking a collision.
    last_long_video = get_last_scheduled_date(
        {k: v for k, v in tracker.items() if v.get("type") == "long_video"}
    )
    publish_at = get_next_friday_6pm(after=last_long_video).isoformat()

    file_mb = Path(video_path).stat().st_size / 1_048_576

    print(f"\n  🎬  {'[DRY RUN] ' if dry_run else ''}Uploading long video: {Path(video_path).name}  ({file_mb:.1f} MB)")
    print(f"       Title    : {meta['title']}")
    print(f"       Hashtags : {hashtag_line}")
    print(f"       Tags ({len(merged_tags)}, {sum(len(t) for t in merged_tags) + max(len(merged_tags)-1, 0)} chars): {merged_tags}")
    print(f"       Schedule : {publish_at}")
    print(f"       Thumbnail: {thumbnail_path if thumbnail_path else '(none found — skipping)'}")

    if dry_run:
        print(f"       [DRY RUN] — no upload made")
        return "dry_run_id", publish_at

    body = {
        "snippet": {
            "title":       meta["title"][:100],
            "description": full_description,
            "tags":        merged_tags,
            "categoryId":  DEFAULT_CATEGORY,
        },
        "status": {
            "privacyStatus":           "private",
            "selfDeclaredMadeForKids": False,
            "publishAt":               publish_at,
        },
    }

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/*",
        resumable=True,
        chunksize=5 * 1024 * 1024
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media
    )

    response = None
    attempt  = 0

    while response is None:
        attempt += 1
        try:
            status, response = request.next_chunk()
            if status:
                pct = int(status.progress() * 100)
                print(f"       Upload progress: {pct}%", end="\r")
        except Exception as e:
            print(f"\n  ⚠️   Upload error (attempt {attempt}): {e}")
            if attempt >= 3:
                print(f"  ❌  Long video upload failed after 3 attempts: {video_path}")
                return None, publish_at
            time.sleep(5 * attempt)

    video_id = response.get("id")
    print(f"\n  ✅  Uploaded → https://youtu.be/{video_id}  (private/scheduled)")

    if thumbnail_path:
        set_thumbnail(youtube, video_id, thumbnail_path)

    return video_id, publish_at


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Upload The Last Signal Shorts to YouTube")
    parser.add_argument("--episode",       type=int, default=None,  help="Episode number (e.g. 9) — auto-detected if omitted")
    parser.add_argument("--dry-run",       action="store_true",     help="Print metadata, skip upload")
    parser.add_argument("--reset-tracker", action="store_true",     help="Ignore tracker and re-upload all shorts")
    parser.add_argument("--batch",         type=int, default=5,     help="How many shorts to upload per run (default: 5)")
    args = parser.parse_args()

    # ── Locate files ──────────────────────────────────────────────────────────
    excel_path = find_excel(args.episode)
    ep_num     = get_ep_num(excel_path)
    ep         = f"EP{ep_num:02d}"
    shorts_dir = Path("shorts")

    print(f"\n{'═'*60}")
    print(f"  THE LAST SIGNAL — SHORTS UPLOADER")
    print(f"  Episode {ep_num:02d}")
    print(f"{'═'*60}")

    # ── Load tracker ─────────────────────────────────────────────────────────
    tracker = {} if args.reset_tracker else load_tracker()
    if args.reset_tracker:
        print("⚠️   Tracker reset — all shorts will be re-uploaded")

    # ── Load episode metadata ─────────────────────────────────────────────────
    print(f"\n📋  Loading metadata from {excel_path}")
    meta = load_seo_metadata(excel_path)

    if not meta["title"]:
        sys.exit(
            "❌  Could not read title from SEO sheet.\n"
            "    Check that the SEO sheet has 'Recommended Title' and 'Description' rows."
        )

    print(f"    Episode title : {meta['title']}")
    print(f"    Tags found    : {len(meta['tags'])}")

    # ── Find shorts ───────────────────────────────────────────────────────────
    # Soft-checked (not a hard exit) — an episode might have only a long video
    # ready, or vice versa; the two are uploaded independently below.
    short_files = sorted(shorts_dir.glob("*.mp4")) if shorts_dir.exists() else []
    if not short_files:
        print(f"\n⏭️   No shorts found in {shorts_dir}/ — skipping Shorts upload")

    # Filter out already-uploaded files (unless reset). Tracker keys are
    # "EP##_filename" — shorts filenames are generic (short_scene_01.mp4 etc.)
    # and get reused every episode, so a bare-filename key would wrongly mark
    # a brand new episode's shorts as already uploaded the moment the next
    # episode's generate_shorts.py run overwrites the same filenames.
    pending_all = [f for f in short_files if f"{ep}_{f.name}" not in tracker]
    already_done = len(short_files) - len(pending_all)

    # Pick a random batch from the pending pool
    random.shuffle(pending_all)
    pending = pending_all[:args.batch]

    if short_files:
        print(f"\n📱  Shorts found   : {len(short_files)}")
        print(f"    Already done   : {already_done}  (skipping)")
        print(f"    Pending pool   : {len(pending_all)}")
        print(f"    This batch     : {len(pending)}  (random pick)")

    if short_files and not pending_all:
        print("\n✅  All shorts already uploaded. Use --reset-tracker to re-upload.")

    # ── Find long-form video (+ thumbnail) ────────────────────────────────────
    long_video_path = find_long_video(ep)
    thumbnail_path  = find_thumbnail(ep)
    long_video_key  = f"{ep}_LONGVIDEO"
    long_video_pending = long_video_path is not None and long_video_key not in tracker

    if long_video_path is None:
        print(f"\n⏭️   No long-form video found ({ep}_TheLastSignal_HD.mp4) — skipping")
    elif not long_video_pending:
        print(f"\n✅  Long-form video already uploaded for {ep} — skipping")
    else:
        print(f"\n🎬  Long-form video found: {long_video_path.name}")
        if thumbnail_path is None:
            print(f"    ⚠️   No thumbnail found ({ep}_Thumbnail.jpg) — uploading without a custom thumbnail")

    if not pending and not long_video_pending:
        print("\n✅  Nothing new to upload.")
        return

    # ── Authenticate ─────────────────────────────────────────────────────────
    if not args.dry_run:
        print(f"\n🔐  Authenticating YouTube account...")
        youtube = authenticate()
        print(f"    ✅  Authenticated")
    else:
        youtube = None
        print(f"\n🔍  DRY RUN — no authentication needed")

    # ── Generate schedule slots for pending shorts ────────────────────────────
    # global_position/last_scheduled span ALL episodes (not just this one), so
    # a new episode's shorts continue the same rolling queue instead of
    # restarting from "tomorrow" and overlapping dates already committed by a
    # previous episode's run.
    last_scheduled  = get_last_scheduled_date(tracker)
    global_position = len(tracker)

    if pending:
        if last_scheduled:
            print(f"\n📅  Last scheduled short: {last_scheduled.isoformat()} — continuing queue after that date")
        else:
            print(f"\n📅  No prior schedule found — starting from tomorrow")

    schedules = get_shorts_schedule(len(pending), global_position=global_position, start_after=last_scheduled)

    # ── Upload each pending short ─────────────────────────────────────────────
    print(f"\n{'─'*60}")
    uploaded_count  = 0
    failed_count    = 0

    for i, short_path in enumerate(pending):
        # Extract scene label from filename (e.g. short_scene_01 → Scene 01)
        m = re.search(r"short_scene_(\w+)", short_path.stem)
        if m:
            scene_label = "Scene " + m.group(1).replace("_", " ").title()
        else:
            scene_label = short_path.stem.replace("_", " ").title()

        print(f"\n[{i+1}/{len(pending)}] {short_path.name}")
        print(f"  Scene label : {scene_label}")

        # Generate per-short SEO via Gemini
        seo = generate_short_seo(
            episode_title=meta["title"],
            episode_description=meta["description"],
            scene_label=scene_label
        )

        publish_at = schedules[i] if i < len(schedules) else None

        video_id = upload_short(
            youtube,
            video_path=short_path,
            title=seo["title"],
            description=meta["description"],
            tags=meta["tags"],
            hashtags=seo["hashtags"],
            publish_at=publish_at,
            dry_run=args.dry_run
        )

        if video_id:
            uploaded_count += 1
            # Record in tracker — keyed by "EP##_filename" (see pending_all above)
            tracker[f"{ep}_{short_path.name}"] = {
                "video_id":    video_id,
                "title":       seo["title"],
                "hashtags":    seo["hashtags"],
                "schedule":    publish_at,
                "uploaded_at": datetime.now(IST).isoformat(),
                "episode":     ep_num,
                "dry_run":     args.dry_run
            }
            # Save tracker after each successful upload (crash-safe)
            if not args.dry_run:
                save_tracker(tracker)
        else:
            failed_count += 1

        # Polite delay between uploads (avoids quota hammering)
        if not args.dry_run and i < len(pending) - 1:
            time.sleep(3)

    # ── Upload the long-form video, if one is pending ─────────────────────────
    long_video_id = None
    if long_video_pending:
        print(f"\n{'─'*60}")
        long_video_id, long_publish_at = upload_long_video(
            youtube,
            video_path=long_video_path,
            meta=meta,
            tracker=tracker,
            thumbnail_path=thumbnail_path,
            dry_run=args.dry_run
        )

        if long_video_id:
            tracker[long_video_key] = {
                "video_id":    long_video_id,
                "title":       meta["title"],
                "hashtags":    meta["hashtags"],
                "schedule":    long_publish_at,
                "uploaded_at": datetime.now(IST).isoformat(),
                "episode":     ep_num,
                "type":        "long_video",
                "dry_run":     args.dry_run
            }
            if not args.dry_run:
                save_tracker(tracker)

    # ── Summary ───────────────────────────────────────────────────────────────
    print(f"\n{'═'*60}")
    print(f"  UPLOAD SUMMARY — Episode {ep_num:02d}")
    print(f"{'═'*60}")
    print(f"  ✅  Shorts uploaded   : {uploaded_count}")
    print(f"  ❌  Shorts failed     : {failed_count}")
    print(f"  ⏭   Shorts done      : {already_done}")
    print(f"  🎬  Long video        : {'uploaded' if long_video_id else ('pending — failed' if long_video_pending else 'n/a')}")
    print(f"  📂  Tracker file      : {TRACKER_FILE}")

    if not args.dry_run and uploaded_count > 0:
        print(f"\n  📅  Shorts scheduled Mon–Fri, rotating 6:00 AM / 8:00 PM / 3:00 PM IST.")
        print(f"      Check YouTube Studio → Content → Scheduled to verify dates.")

    if not args.dry_run and long_video_id:
        print(f"  📅  Long video scheduled for {tracker[long_video_key]['schedule']}.")

    if failed_count > 0:
        print(f"\n  ⚠️   {failed_count} short(s) failed to upload.")
        print(f"      Re-run the same command to retry — tracker skips successful ones.")

    print()


if __name__ == "__main__":
    main()
