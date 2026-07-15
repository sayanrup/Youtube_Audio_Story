#!/usr/bin/env python3
"""
generate_subtitles.py — The Last Signal Pipeline
Reads Script sheet from EP##_TheLastSignal.xlsx
Generates:
  EP##_TheLastSignal.srt  → upload to YouTube Studio
  EP##_TheLastSignal.ass  → burned into video by assemble_video.py

Timing estimated from character count + Kokoro speech rate.
--refine mode cross-checks against actual WAV file durations using librosa.

Usage:
    python generate_subtitles.py              # estimate from char count
    python generate_subtitles.py --refine     # refine timing from actual WAVs
    python generate_subtitles.py --srt-only   # .srt output only
    python generate_subtitles.py --ass-only   # .ass output only
    python generate_subtitles.py --dry-run    # preview first 10 blocks
    python generate_subtitles.py --episode 4  # specify episode

Install:
    pip install openpyxl librosa  (librosa only needed for --refine)
"""

import os, sys, argparse, glob, re, textwrap
from pathlib import Path
import openpyxl

# ── Speech rate constants (chars/sec at each Kokoro speed) ────────────────────
# Adjust these at the top if Kokoro behaviour changes after an update
CHARS_PER_SEC = {
    "default":  14.0,   # speed 0.96
    "action":   13.0,   # speed 1.00 (Scene 4)
    "emotion":  15.0,   # speed 0.90 (Scene 6)
}

# ── ASS style definition ───────────────────────────────────────────────────────
ASS_HEADER = """\
[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,52,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,2,1,2,10,10,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

# ── Helpers ────────────────────────────────────────────────────────────────────
def find_excel(episode_num=None):
    if episode_num:
        matches = glob.glob(f"EP{episode_num:02d}_TheLastSignal.xlsx")
    else:
        matches = glob.glob("EP*_TheLastSignal.xlsx")
    if not matches:
        sys.exit("❌  No EP*_TheLastSignal.xlsx found in current directory.")
    return matches[0]

def get_episode_num(filename):
    m = re.search(r'EP(\d+)', Path(filename).name)
    return int(m.group(1)) if m else 1

def ep_prefix(n):
    return f"EP{n:02d}"

def srt_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds - int(seconds)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def ass_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"

def get_speech_rate(speed):
    speed = float(speed)
    if speed >= 1.00:
        return CHARS_PER_SEC["action"]
    elif speed <= 0.91:
        return CHARS_PER_SEC["emotion"]
    else:
        return CHARS_PER_SEC["default"]

def split_into_subtitle_blocks(text, max_words=10):
    """Split text into subtitle blocks of max_words each, breaking at natural pauses."""
    # Normalize whitespace but preserve sentence breaks
    text = re.sub(r'\n+', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()

    words = text.split()
    blocks = []
    current = []

    for word in words:
        current.append(word)
        # Natural break points
        joined = " ".join(current)
        ends_sentence = word.endswith(('.', '!', '?', '...', '—'))
        if len(current) >= max_words or (ends_sentence and len(current) >= 5):
            blocks.append(joined)
            current = []

    if current:
        blocks.append(" ".join(current))

    return blocks

def estimate_chunk_duration(text, speed):
    """Estimate duration in seconds from character count and speech rate."""
    # Remove pacing tags from duration estimate
    clean = re.sub(r'\.{3}|—', '', text)
    chars = len(clean.strip())
    rate  = get_speech_rate(speed)
    return chars / rate

def get_wav_duration(wav_path):
    """Get actual WAV duration using librosa (--refine mode only)."""
    try:
        import librosa
        duration = librosa.get_duration(path=str(wav_path))
        return duration
    except Exception as e:
        print(f"    ⚠️  Could not read {wav_path}: {e}")
        return None

# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Generate subtitles for The Last Signal")
    parser.add_argument("--refine",   action="store_true", help="Refine timing from actual WAV files")
    parser.add_argument("--srt-only", action="store_true")
    parser.add_argument("--ass-only", action="store_true")
    parser.add_argument("--dry-run",  action="store_true", help="Preview first 10 blocks only")
    parser.add_argument("--episode",  type=int)
    args = parser.parse_args()

    excel_path = find_excel(args.episode)
    ep_num     = get_episode_num(excel_path)
    ep         = ep_prefix(ep_num)

    srt_path = Path(f"{ep}_TheLastSignal.srt")
    ass_path = Path(f"{ep}_TheLastSignal.ass")

    print(f"📂  Episode {ep_num:02d} — reading: {excel_path}")

    wb = openpyxl.load_workbook(excel_path)
    if "Script" not in wb.sheetnames:
        sys.exit("❌  Sheet 'Script' not found in Excel file.")
    ws = wb["Script"]

    # Build header map
    headers = {}
    for cell in ws[1]:
        if cell.value:
            headers[str(cell.value).strip()] = cell.column - 1

    for h in ["Chunk#", "Scene", "Character", "Speed", "Text"]:
        if h not in headers:
            sys.exit(f"❌  Column '{h}' missing from Script sheet.")

    # Load all rows
    script_rows = []
    for row in ws.iter_rows(min_row=2):
        text = row[headers["Text"]].value
        if not text or not str(text).strip():
            continue
        script_rows.append({
            "chunk":   row[headers["Chunk#"]].value,
            "scene":   str(row[headers["Scene"]].value or "").strip().zfill(2),
            "character": str(row[headers["Character"]].value or "NARRATOR").upper(),
            "speed":   float(row[headers["Speed"]].value or 0.96),
            "text":    str(text).strip(),
        })

    # ── Refine mode: load actual WAV durations ─────────────────────────────────
    SILENCE_GAP       = 0.4  # 400ms between chunks — must be defined before use below
    scene_durations   = {}
    scene_start_times = {}

    if args.refine:
        print("🔍  REFINE MODE — loading actual WAV durations")
        scenes = sorted(set(r["scene"] for r in script_rows))
        for scene_id in scenes:
            if scene_id == "09":
                wav_path = Path(f"{ep}_EndScreen.wav")
            else:
                wav_path = Path(f"{ep}_Scene{scene_id}.wav")

            if wav_path.exists():
                dur = get_wav_duration(wav_path)
                if dur:
                    scene_durations[scene_id] = dur
                    print(f"    Scene {scene_id}: {dur:.2f}s from {wav_path.name}")
            else:
                print(f"    ⚠️  {wav_path} not found — using estimate for Scene {scene_id}")

        # Build real cumulative start times from actual WAV durations.
        cumulative = 0.0
        for scene_id in sorted(scenes):
            scene_start_times[scene_id] = cumulative
            dur = scene_durations.get(scene_id)
            if dur:
                cumulative += dur
            else:
                scene_chunks = [r for r in script_rows if r["scene"] == scene_id]
                cumulative += sum(
                    estimate_chunk_duration(r["text"], r["speed"]) + SILENCE_GAP
                    for r in scene_chunks
                )

        print(f"\n    📊  Real scene start times:")
        for sid, t in sorted(scene_start_times.items()):
            print(f"        Scene {sid}: {t:.2f}s ({t/60:.1f} min)")

    # ── Build subtitle blocks ──────────────────────────────────────────────────
    subtitle_blocks = []
    current_time  = 0.0
    block_index   = 1
    current_scene = None

    for row in script_rows:
        chunk_text = row["text"]
        speed      = row["speed"]
        scene_id   = row["scene"]

        # Refine mode: snap current_time to real scene start at each scene boundary
        if args.refine and scene_id != current_scene:
            if scene_id in scene_start_times:
                current_time = scene_start_times[scene_id]
            current_scene = scene_id

        chunk_duration = estimate_chunk_duration(chunk_text, speed)

        # Refine mode: proportionally scale chunk estimates to fill real scene duration
        if args.refine and scene_id in scene_durations:
            scene_chunks = [r for r in script_rows if r["scene"] == scene_id]
            total_estimated = sum(
                estimate_chunk_duration(r["text"], r["speed"]) + SILENCE_GAP
                for r in scene_chunks
            )
            if total_estimated > 0:
                chunk_duration = chunk_duration * (scene_durations[scene_id] / total_estimated)

        # Split chunk text into subtitle display blocks
        subtitle_lines = split_into_subtitle_blocks(chunk_text, max_words=10)
        if not subtitle_lines:
            current_time += chunk_duration + SILENCE_GAP
            continue

        time_per_block = chunk_duration / len(subtitle_lines)
        time_per_block = max(2.0, min(6.0, time_per_block))  # clamp 2–6 seconds

        for line in subtitle_lines:
            start = current_time
            end   = current_time + time_per_block
            subtitle_blocks.append({
                "index": block_index,
                "start": start,
                "end":   end,
                "text":  line,
            })
            current_time = end
            block_index += 1

        current_time += SILENCE_GAP

    print(f"📝  Generated {len(subtitle_blocks)} subtitle blocks")
    print(f"⏱️   Estimated total duration: {current_time:.1f}s ({current_time/60:.1f} min)")

    if args.dry_run:
        print("\n🔍  DRY RUN — first 10 blocks:\n")
        for b in subtitle_blocks[:10]:
            print(f"  [{b['index']}] {srt_time(b['start'])} → {srt_time(b['end'])}")
            print(f"      {b['text']}\n")
        return

    # ── Write SRT ─────────────────────────────────────────────────────────────
    if not args.ass_only:
        with open(srt_path, "w", encoding="utf-8") as f:
            for b in subtitle_blocks:
                f.write(f"{b['index']}\n")
                f.write(f"{srt_time(b['start'])} --> {srt_time(b['end'])}\n")
                f.write(f"{b['text']}\n\n")
        print(f"✅  SRT → {srt_path}")

    # ── Write ASS ─────────────────────────────────────────────────────────────
    if not args.srt_only:
        with open(ass_path, "w", encoding="utf-8") as f:
            f.write(ASS_HEADER)
            for b in subtitle_blocks:
                start = ass_time(b["start"])
                end   = ass_time(b["end"])
                text  = b["text"].replace("\n", "\\N")
                f.write(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{text}\n")
        print(f"✅  ASS → {ass_path}")

    print(f"\n📋  Upload {srt_path} to YouTube Studio → Subtitles")
    print(f"📋  {ass_path} will be burned in by assemble_video.py automatically")

if __name__ == "__main__":
    main()
