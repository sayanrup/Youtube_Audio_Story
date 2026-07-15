#!/usr/bin/env python3
"""
test_kokoro_voices.py — The Last Signal Pipeline
Synthesizes one script chunk (default: Scene 01 / Chunk# 2) in every available
Kokoro voice, so you can audition voice quality before picking a narration or
side-character voice pool.

Kokoro on this machine's CPU runs at roughly real-time speed (~60s to
synthesize a ~900-char paragraph) — auditioning the FULL chunk across all ~53
voices would take the better part of an hour. By default this truncates to a
shorter snippet (still several sentences — plenty to judge tone/quality) so a
full run finishes in a few minutes. Pass --max-chars 0 for the untruncated
chunk if you want to hear the whole thing per voice.

Must run under kokoro_env (kokoro-onnx requires Python >=3.10,<3.14):
    kokoro_env\\Scripts\\python.exe test_kokoro_voices.py
    kokoro_env\\Scripts\\python.exe test_kokoro_voices.py --episode 17
    kokoro_env\\Scripts\\python.exe test_kokoro_voices.py --scene 02 --chunk 5 --speed 1.0
    kokoro_env\\Scripts\\python.exe test_kokoro_voices.py --max-chars 0   # full chunk, slow

Install (one-time, into kokoro_env):
    kokoro_env\\Scripts\\pip install openpyxl
"""

import sys
import glob
import time
import argparse
from pathlib import Path

import openpyxl
from kokoro_onnx import Kokoro
import soundfile as sf

MODEL_PATH  = Path(__file__).parent / "kokoro_models" / "kokoro-v1.0.int8.onnx"
VOICES_PATH = Path(__file__).parent / "kokoro_models" / "voices-v1.0.bin"
OUTPUT_DIR  = Path(__file__).parent / "voice_test"


def find_excel(episode_num=None):
    if episode_num:
        matches = glob.glob(f"EP{episode_num:02d}_TheLastSignal.xlsx")
    else:
        matches = glob.glob("EP*_TheLastSignal.xlsx")
    if not matches:
        sys.exit("❌  No EP*_TheLastSignal.xlsx found in current directory.")
    return matches[0]


def get_chunk_text(excel_path, scene, chunk_num):
    wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
    ws = wb["Script"]

    headers = {}
    for cell in ws[1]:
        if cell.value:
            headers[str(cell.value).strip()] = cell.column - 1

    for row in ws.iter_rows(min_row=2):
        row_scene = str(row[headers["Scene"]].value or "").strip().zfill(2)
        row_chunk = row[headers["Chunk#"]].value
        if row_scene == scene and row_chunk == chunk_num:
            return str(row[headers["Text"]].value or "").strip()

    sys.exit(f"❌  No row found for Scene {scene}, Chunk# {chunk_num} in {excel_path}")


def truncate_at_sentence(text, max_chars):
    """Cut text to roughly max_chars, ending at the nearest sentence boundary
    so the sample doesn't stop mid-word."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    for punct in (".", "!", "?"):
        idx = cut.rfind(punct)
        if idx > max_chars * 0.4:   # don't cut too short if a boundary is very early
            return cut[:idx + 1]
    return cut.rsplit(" ", 1)[0] + "..."


def main():
    parser = argparse.ArgumentParser(description="Audition every Kokoro voice on one script chunk")
    parser.add_argument("--episode",   type=int, help="Episode number (e.g. 17)")
    parser.add_argument("--scene",     default="01", help="Scene number, zero-padded (default: 01)")
    parser.add_argument("--chunk",     type=int, default=2, help="Chunk# to test (default: 2)")
    parser.add_argument("--speed",     type=float, default=0.96, help="Synthesis speed (default: 0.96)")
    parser.add_argument("--max-chars", type=int, default=200,
                         help="Truncate text to ~N chars at a sentence boundary for a fast audition "
                              "(default: 200). Use 0 for the full, untruncated chunk.")
    args = parser.parse_args()

    if not MODEL_PATH.exists() or not VOICES_PATH.exists():
        sys.exit(f"❌  Kokoro model files not found in {MODEL_PATH.parent}")

    excel_path = find_excel(args.episode)
    scene = str(args.scene).strip().zfill(2)
    full_text = get_chunk_text(excel_path, scene, args.chunk)
    text = truncate_at_sentence(full_text, args.max_chars)

    print(f"📂  {excel_path} — Scene {scene}, Chunk# {args.chunk}")
    print(f"📝  Full chunk: {len(full_text)} chars | Using: {len(text)} chars")
    print(f"    \"{text}\"\n")

    OUTPUT_DIR.mkdir(exist_ok=True)

    print("🔊  Loading Kokoro model...")
    kokoro = Kokoro(str(MODEL_PATH), str(VOICES_PATH))
    voices = kokoro.get_voices()
    print(f"🎙️   {len(voices)} voices available — synthesizing all...\n")

    start = time.time()
    for i, voice in enumerate(voices, 1):
        out_path = OUTPUT_DIR / f"{voice}.wav"
        t0 = time.time()
        try:
            samples, sample_rate = kokoro.create(text, voice=voice, speed=args.speed, lang="en-us")
            sf.write(str(out_path), samples, sample_rate)
            elapsed = time.time() - t0
            remaining = elapsed * (len(voices) - i)
            print(f"  ✅  [{i}/{len(voices)}] {voice}.wav ({elapsed:.1f}s | ~{remaining/60:.1f} min left)")
        except Exception as e:
            print(f"  ❌  [{i}/{len(voices)}] {voice} failed: {e}")

    print(f"\n✅  Done — {len(voices)} voice samples in {OUTPUT_DIR}/ ({(time.time()-start)/60:.1f} min total)")


if __name__ == "__main__":
    main()
