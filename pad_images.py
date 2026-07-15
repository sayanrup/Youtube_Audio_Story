#!/usr/bin/env python3
"""
pad_images.py — The Last Signal Pipeline
Run ONLY if assemble_video.py --dry-run shows: audio > video length

Cycles existing images to fill the gap — zero API cost.
Copies and renames images numerically continuing from the last image.

Usage:
    python pad_images.py                  # auto-detect and pad
    python pad_images.py --episode 4      # specify episode
    python pad_images.py --dry-run        # show what would be added, don't copy

Install:
    pip install openpyxl
    ffprobe must be on PATH (part of ffmpeg install)
"""

import os, sys, argparse, glob, re, shutil, subprocess
from pathlib import Path

CLIP_DURATION = 20.0   # seconds per image (must match assemble_video.py)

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

def get_audio_duration(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True
    )
    try:
        return float(result.stdout.strip())
    except:
        return 0.0

def main():
    parser = argparse.ArgumentParser(description="Pad image pool for The Last Signal")
    parser.add_argument("--dry-run",  action="store_true")
    parser.add_argument("--episode",  type=int)
    args = parser.parse_args()

    excel_path = find_excel(args.episode)
    ep_num     = get_episode_num(excel_path)
    ep         = f"EP{ep_num:02d}"
    img_dir    = Path(f"ep{ep_num:02d}_images")
    master_wav = Path(f"{ep}_audio_master.wav")

    if not img_dir.exists():
        sys.exit(f"❌  Image folder not found: {img_dir}/")

    images = sorted(img_dir.glob("*.png"), key=lambda p: int(re.sub(r'\D', '', p.stem) or 0))
    if not images:
        sys.exit(f"❌  No images found in {img_dir}/")

    video_dur = len(images) * CLIP_DURATION

    if master_wav.exists():
        audio_dur = get_audio_duration(master_wav)
    else:
        # Try to estimate from individual scene WAVs
        scene_wavs = glob.glob(f"{ep}_*.wav")
        audio_dur  = sum(get_audio_duration(w) for w in scene_wavs)
        if audio_dur == 0:
            sys.exit(f"❌  No audio files found. Run generate_audio.py + stage0 first.")
        print(f"⚠️   audio_master.wav not found — estimating from scene WAVs")

    print(f"\n📊  Current state:")
    print(f"    Images:      {len(images)}")
    print(f"    Video dur:   {video_dur:.1f}s  ({video_dur/60:.1f} min)")
    print(f"    Audio dur:   {audio_dur:.1f}s  ({audio_dur/60:.1f} min)")
    print(f"    Gap:         {audio_dur - video_dur:.1f}s")

    if audio_dur <= video_dur:
        print(f"\n✅  Video is already long enough — no padding needed")
        return

    # Calculate how many extra images needed
    gap_seconds  = audio_dur - video_dur
    extra_needed = int(gap_seconds / CLIP_DURATION) + 2  # +2 buffer

    print(f"\n➕  Adding {extra_needed} images to cover {gap_seconds:.1f}s gap (+ buffer)")

    # Cycle through all existing images — the cold open (Zone 1) was removed,
    # so every image here is already a Zone 2 scene image; no skip needed.
    pool = images

    last_num = int(re.sub(r'\D', '', images[-1].stem) or len(images))
    added    = 0

    for i in range(extra_needed):
        source     = pool[i % len(pool)]
        new_num    = last_num + i + 1
        dest       = img_dir / f"{new_num}.png"

        if args.dry_run:
            print(f"  [DRY RUN] Would copy {source.name} → {dest.name}")
        else:
            shutil.copy2(source, dest)
            print(f"  ✅  {source.name} → {dest.name}")
        added += 1

    new_video_dur = (len(images) + added) * CLIP_DURATION
    print(f"\n✅  Padding complete")
    print(f"    New image count: {len(images) + added}")
    print(f"    New video dur:   {new_video_dur:.1f}s  ({new_video_dur/60:.1f} min)")
    print(f"\n    Re-run: python assemble_video.py --dry-run  (verify before assembling)")

if __name__ == "__main__":
    main()
