#!/usr/bin/env python3
"""
generate_audio.py — The Last Signal Pipeline
Reads Script sheet from EP##_TheLastSignal.xlsx
Generates all audio locally via Kokoro — both narration and side characters.

Script sheet expected columns:
  Chunk#  | Scene | Scene_Name | Character | Voice | Speed | Text | Status | Audio_File

  Scene "01"–"08"   → main scenes
  Scene "09"        → end screen
  Character NARRATOR → Kokoro, voice from the Voice column (rotates per episode)
  Character [Name]  → Kokoro, voice from the Voice column (assigned per character)

Usage:
    python generate_audio.py                    # full run (all audio)
    python generate_audio.py --narration-only   # narrator only
    python generate_audio.py --sidechars-only   # side characters only
    python generate_audio.py --resume           # skip chunks already DONE
    python generate_audio.py --episode 4        # specify episode

Install:
    pip install openpyxl
    Kokoro runs locally via kokoro_env/ (see kokoro_worker.py) — no API key needed.

    ffmpeg must be on PATH (used for stitching)
"""

import os, sys, time, argparse, glob, re, json, subprocess, shutil, tempfile
from pathlib import Path
import openpyxl

# ── Config ─────────────────────────────────────────────────────────────────────
# Kokoro runs locally through kokoro_worker.py under a dedicated Python 3.11 venv
# (kokoro-onnx requires Python >=3.10,<3.14; this project runs on 3.14).
KOKORO_VENV_PYTHON = Path(__file__).parent / "kokoro_env" / "Scripts" / "python.exe"
KOKORO_WORKER       = Path(__file__).parent / "kokoro_worker.py"
KOKORO_MODEL_DIR    = Path(__file__).parent / "kokoro_models"

SILENCE_MS       = 400             # ms silence between chunks within a scene
SIDECHAR_PAD_MS  = 400             # ms silence before + after each side char block
MAX_RETRIES      = 3
RETRY_DELAY      = 2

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

def save_workbook_safely(wb, excel_path):
    """Save the workbook, retrying if the file is locked (e.g. open in Excel)
    instead of crashing the whole run over a transient file lock — every
    chunk of audio generated so far would otherwise be wasted."""
    while True:
        try:
            wb.save(excel_path)
            return
        except PermissionError:
            print(f"\n❌  PERMISSION ERROR: Could not save '{excel_path}'.")
            print("    ⚠️  File is likely open in Excel or locked by another program.")
            input("    👉  Close the file and press ENTER to retry...")

def ep_prefix(n):
    return f"EP{n:02d}"

def ffmpeg(*args, check=True):
    cmd = ["ffmpeg", "-y", "-loglevel", "error"] + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if check and result.returncode != 0:
        print(f"❌  FFmpeg error:\n{result.stderr}")
        raise RuntimeError("FFmpeg failed")
    return result

def make_silence_wav(path, duration_ms, sample_rate=22050):
    """Generate a WAV file of silence using ffmpeg."""
    duration_s = duration_ms / 1000.0
    ffmpeg("-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl=mono",
           "-t", str(duration_s), "-ar", str(sample_rate), "-ac", "1", str(path))

def concat_wavs(wav_list, output_path):
    """Concatenate WAV files using ffmpeg concat filter."""
    if len(wav_list) == 1:
        shutil.copy(wav_list[0], output_path)
        return
    # Build filter_complex concat
    inputs = []
    for w in wav_list:
        inputs += ["-i", str(w)]
    n = len(wav_list)
    filter_str = "".join(f"[{i}:a]" for i in range(n)) + f"concat=n={n}:v=0:a=1[out]"
    ffmpeg(*inputs, "-filter_complex", filter_str, "-map", "[out]",
           "-ar", "44100", "-ac", "1", str(output_path))

# ── API calls ──────────────────────────────────────────────────────────────────
def call_kokoro(text, voice, speed, output_path):
    """Synthesize speech with local Kokoro (via kokoro_worker.py under kokoro_env/)."""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8") as tf:
                tf.write(text)
                text_file = tf.name
            try:
                result = subprocess.run(
                    [str(KOKORO_VENV_PYTHON), str(KOKORO_WORKER),
                     "--text-file", text_file,
                     "--voice", voice,
                     "--speed", str(speed),
                     "--out", str(output_path)],
                    capture_output=True, text=True, timeout=300
                )
                if result.returncode != 0:
                    raise RuntimeError(result.stderr.strip() or "kokoro_worker.py failed")
                if not Path(output_path).exists():
                    raise RuntimeError("kokoro_worker.py reported success but no output file was written")
            finally:
                os.unlink(text_file)
            return True
        except Exception as e:
            print(f"    ⚠️  Kokoro attempt {attempt}/{MAX_RETRIES}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY * attempt)
    return False

# ── Excel reading ──────────────────────────────────────────────────────────────
def load_script_rows(ws):
    """Parse Script sheet into list of dicts."""
    headers = {}
    for cell in ws[1]:
        if cell.value:
            headers[str(cell.value).strip()] = cell.column - 1

    required = ["Chunk#", "Scene", "Character", "Voice", "Speed", "Text", "Status"]
    for h in required:
        if h not in headers:
            sys.exit(f"❌  Column '{h}' missing from Script sheet.")

    rows = []
    for row in ws.iter_rows(min_row=2):
        text = row[headers["Text"]].value
        if not text or not str(text).strip():
            continue
        rows.append({
            "chunk":     row[headers["Chunk#"]].value,
            "scene":     str(row[headers["Scene"]].value or "").strip().zfill(2),
            "scene_name":row[headers.get("Scene_Name", headers.get("Scene", 0))].value,
            "character": str(row[headers["Character"]].value or "NARRATOR").strip().upper(),
            "voice":     str(row[headers["Voice"]].value or "am_michael").strip(),
            "speed":     float(row[headers["Speed"]].value or 0.96),
            "text":      str(text).strip(),
            "status_cell": row[headers["Status"]],
            "audio_cell":  row[headers.get("Audio_File", headers["Status"])],
            "is_narrator": str(row[headers["Character"]].value or "NARRATOR").strip().upper() == "NARRATOR",
        })
    return rows

# ── Processing ─────────────────────────────────────────────────────────────────
def process_narration(rows, temp_dir, wb, excel_path, resume=False):
    """Synthesize narration audio locally via Kokoro, using each row's own
    Voice column (script.py assigns one narrator voice per episode, rotated).
    Writes each chunk to temp_dir only — final per-scene WAVs are built by
    stitch_scenes() below, so side-character lines can be interleaved in their
    correct position rather than skipped over."""
    narrator_rows = [r for r in rows if r["is_narrator"]]
    if not narrator_rows:
        print("⚠️   No narrator rows found — skipping")
        return

    print(f"\n🎙️   NARRATION — {len(narrator_rows)} chunks (Kokoro)")

    for r in narrator_rows:
        chunk_num  = r["chunk"]
        status     = str(r["status_cell"].value or "TODO").upper()
        chunk_path = temp_dir / f"chunk_{chunk_num}.wav"

        if resume and status == "DONE" and chunk_path.exists():
            print(f"    ⏭️   Chunk {chunk_num} — DONE, reusing")
            continue

        print(f"    🔊  Chunk {chunk_num} (Scene {r['scene']}) — Kokoro {r['voice']} ({len(r['text'])} chars, speed {r['speed']})...")
        success = call_kokoro(r["text"], r["voice"], r["speed"], str(chunk_path))

        r["status_cell"].value = "DONE" if success else "FAILED"
        save_workbook_safely(wb, excel_path)

        if success:
            print(f"        ✅  chunk_{chunk_num}.wav")
        else:
            print(f"        ❌  Chunk {chunk_num} FAILED")

        time.sleep(0.2)

def process_sidechars(rows, ep, temp_dir, wb, excel_path, resume=False):
    """Synthesize side-character audio locally via Kokoro, using each row's own
    Voice column (script.py assigns one stable Kokoro voice per named character,
    drawn from a pool disjoint from the episode's narrator voice). Writes each
    chunk to temp_dir (picked up by stitch_scenes(), same as narration) plus a
    standalone archival WAV per line for quick manual review."""
    sidechar_rows = [r for r in rows if not r["is_narrator"]]
    if not sidechar_rows:
        print("⚠️   No side character rows found — skipping")
        return

    print(f"\n🎭  SIDE CHARACTERS — {len(sidechar_rows)} lines (Kokoro)")

    for r in sidechar_rows:
        char_name = r["character"].title().replace(" ", "")
        voice     = r["voice"]
        scene_id  = r["scene"]
        chunk_num = r["chunk"]

        chunk_path  = temp_dir / f"chunk_{chunk_num}.wav"
        archive_wav = Path(f"{ep}_{char_name}_Scene{scene_id}.wav")
        status      = str(r["status_cell"].value or "TODO").upper()

        if resume and status == "DONE" and chunk_path.exists():
            print(f"  ⏭️   {char_name} Scene {scene_id} (chunk {chunk_num}) — DONE, skipping")
            continue

        print(f"  🎭  {char_name} (Scene {scene_id}) — Voice: {voice}")
        print(f"      Text: {r['text'][:60]}...")

        success = call_kokoro(r["text"], voice, r["speed"], str(chunk_path))
        if success:
            shutil.copy(chunk_path, archive_wav)
            r["status_cell"].value = "DONE"
            save_workbook_safely(wb, excel_path)
            print(f"      ✅  {archive_wav}")
        else:
            r["status_cell"].value = "FAILED"
            save_workbook_safely(wb, excel_path)
            print(f"      ❌  Failed after {MAX_RETRIES} attempts")

def stitch_scenes(rows, ep, temp_dir):
    """Build final per-scene WAVs by concatenating ALL rows for that scene —
    narrator and side character together, in original chunk order — so
    dialogue actually lands in the assembled episode instead of being skipped.
    A side-character transition gets SIDECHAR_PAD_MS; narrator-to-narrator gets
    the standard SILENCE_MS gap."""
    scenes = {}
    for r in rows:
        scenes.setdefault(r["scene"], []).append(r)

    silence_std = temp_dir / f"silence_{SILENCE_MS}ms.wav"
    if not silence_std.exists():
        make_silence_wav(silence_std, SILENCE_MS)

    if SIDECHAR_PAD_MS != SILENCE_MS:
        silence_side = temp_dir / f"silence_{SIDECHAR_PAD_MS}ms.wav"
        if not silence_side.exists():
            make_silence_wav(silence_side, SIDECHAR_PAD_MS)
    else:
        silence_side = silence_std

    print(f"\n🔗  STITCHING — {len(scenes)} scene(s) (narrator + side character, in order)")

    for scene_id, scene_rows in sorted(scenes.items()):
        scene_rows_sorted = sorted(scene_rows, key=lambda r: r["chunk"])

        chunk_entries = []
        for r in scene_rows_sorted:
            chunk_path = temp_dir / f"chunk_{r['chunk']}.wav"
            if not chunk_path.exists():
                print(f"  ⚠️   Missing audio for chunk {r['chunk']} ({r['character']}) — skipping")
                continue
            chunk_entries.append((chunk_path, r["is_narrator"]))

        if not chunk_entries:
            print(f"  ❌  No audio available for Scene {scene_id} — skipping")
            continue

        scene_out = Path(f"{ep}_EndScreen.wav") if scene_id == "09" else Path(f"{ep}_Scene{scene_id}.wav")

        stitch_list = []
        for i, (wav, is_narr) in enumerate(chunk_entries):
            stitch_list.append(wav)
            if i < len(chunk_entries) - 1:
                next_is_narr = chunk_entries[i + 1][1]
                gap = silence_std if (is_narr and next_is_narr) else silence_side
                stitch_list.append(gap)

        print(f"  📼  Scene {scene_id} ({len(chunk_entries)} chunks) → {scene_out}")
        concat_wavs(stitch_list, scene_out)
        print(f"  ✅  {scene_out}")

# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Generate audio for The Last Signal episode")
    parser.add_argument("--narration-only", action="store_true")
    parser.add_argument("--sidechars-only", action="store_true")
    parser.add_argument("--resume",         action="store_true")
    parser.add_argument("--episode",        type=int)
    args = parser.parse_args()

    # Both narration and side characters run through Kokoro now.
    if not KOKORO_VENV_PYTHON.exists():
        sys.exit(
            f"❌  Kokoro venv not found at {KOKORO_VENV_PYTHON}\n"
            f"    Run: py -3.11 -m venv kokoro_env && "
            f"kokoro_env\\Scripts\\pip install kokoro-onnx soundfile"
        )
    missing_models = [f for f in ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
                       if not (KOKORO_MODEL_DIR / f).exists()]
    if missing_models:
        sys.exit(f"❌  Missing Kokoro model file(s) in {KOKORO_MODEL_DIR}: {missing_models}")

    # Check ffmpeg
    if shutil.which("ffmpeg") is None:
        sys.exit("❌  ffmpeg not found on PATH. Install ffmpeg first.")

    excel_path = find_excel(args.episode)
    ep_num     = get_episode_num(excel_path)
    ep         = ep_prefix(ep_num)
    temp_dir   = Path(f"ep{ep_num:02d}_audio_temp")
    temp_dir.mkdir(exist_ok=True)

    print(f"📂  Episode {ep_num:02d} — reading: {excel_path}")

    wb = openpyxl.load_workbook(excel_path)
    if "Script" not in wb.sheetnames:
        sys.exit("❌  Sheet 'Script' not found in Excel file.")
    ws = wb["Script"]
    rows = load_script_rows(ws)
    print(f"📋  Loaded {len(rows)} script rows")

    # Determine what to run
    run_narr = not args.sidechars_only
    run_side = not args.narration_only

    if run_narr:
        process_narration(rows, temp_dir, wb, excel_path, args.resume)
    if run_side:
        process_sidechars(rows, ep, temp_dir, wb, excel_path, args.resume)

    stitch_scenes(rows, ep, temp_dir)

    print(f"\n✅  Audio generation complete")
    print(f"📁  Scene WAVs → current directory  |  Temp chunks → {temp_dir}/")
    print(f"⚠️   If any chunks FAILED: reset to TODO in Excel, then re-run with --resume")

if __name__ == "__main__":
    main()
