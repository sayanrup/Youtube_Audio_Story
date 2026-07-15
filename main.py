#!/usr/bin/env python3
"""
main.py — The Last Signal Pipeline Orchestrator
Calls all pipeline scripts in the correct order for one episode.

Prerequisites:
    create_episode_excel.py must already be run → EP##_TheLastSignal.xlsx must exist.
    FAL_KEY environment variable must be set (only needed for Step 1 — Flux Schnell images).
    kokoro_env/ + kokoro_models/ must be set up for local Kokoro TTS (see kokoro_worker.py).
    ffmpeg must be on PATH.

Usage:
    python main.py                          # full run, fully automated
    python main.py --episode 5             # specify episode number
    python main.py --resume                # pass --resume to image + thumbnail + audio + assembly steps
    python main.py --skip-images           # skip image generation (already done)
    python main.py --skip-thumbnail        # skip thumbnail generation
    python main.py --skip-audio            # skip all audio generation
    python main.py --skip-subtitles        # skip subtitle generation
    python main.py --skip-assembly         # skip video assembly
    python main.py --skip-shorts           # skip Shorts generation
    python main.py --skip-upload           # skip automatic YouTube upload
    python main.py --workers 4             # parallel workers for assembly stage 1
"""

import os
import sys
import subprocess
import argparse
import glob
import re
from pathlib import Path

# ── Helpers ────────────────────────────────────────────────────────────────────

def find_excel(episode_num=None):
    if episode_num:
        matches = glob.glob(f"EP{episode_num:02d}_TheLastSignal.xlsx")
    else:
        matches = glob.glob("EP*_TheLastSignal.xlsx")
    if not matches:
        sys.exit(
            "❌  No EP*_TheLastSignal.xlsx found.\n"
            "    Run create_episode_excel.py first."
        )
    if len(matches) > 1:
        print(f"⚠️   Multiple Excel files found — using: {matches[0]}")
    return matches[0]


def get_ep_num(filename):
    m = re.search(r"EP(\d+)", Path(filename).name)
    return int(m.group(1)) if m else 1


def run(step_name, cmd, abort_on_failure=True):
    """Run a subprocess command. Abort pipeline on non-zero exit if requested."""
    print(f"\n{'─'*60}")
    print(f"▶  {step_name}")
    print(f"   {' '.join(str(c) for c in cmd)}")
    print(f"{'─'*60}")

    result = subprocess.run([str(c) for c in cmd])

    if result.returncode != 0:
        print(f"\n❌  STEP FAILED: {step_name}  (exit code {result.returncode})")
        if abort_on_failure:
            print("    Pipeline aborted. Fix the issue and re-run with --resume / --skip-* flags.")
            sys.exit(result.returncode)
        else:
            print("    Continuing despite failure (non-critical step).")
    else:
        print(f"\n✅  {step_name} — done")

    return result.returncode


def run_capture(cmd):
    """Run a command and return (returncode, stdout+stderr combined)."""
    result = subprocess.run(
        [str(c) for c in cmd],
        capture_output=True,
        text=True
    )
    combined = result.stdout + result.stderr
    return result.returncode, combined


def needs_padding(ep_num):
    """
    Run assemble_video.py --dry-run and check if padding is needed.
    Returns True if audio is longer than video.
    """
    cmd = ["python", "assemble_video.py", "--dry-run", "--episode", str(ep_num)]
    print(f"\n{'─'*60}")
    print(f"▶  Dry-run: checking video vs audio lengths")
    print(f"   {' '.join(str(c) for c in cmd)}")
    print(f"{'─'*60}")

    _, output = run_capture(cmd)
    print(output)

    if "AUDIO IS LONGER" in output:
        print("⚠️   Padding required — running pad_images.py automatically.")
        return True
    elif "Lengths match" in output:
        print("✅  Lengths match — no padding needed.")
        return False
    else:
        print("⚠️   Could not determine padding status. Proceeding to assembly.")
        return False


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="The Last Signal — full pipeline orchestrator"
    )
    parser.add_argument("--episode",         type=int,            help="Episode number (e.g. 5)")
    parser.add_argument("--resume",          action="store_true", help="Pass --resume to image + thumbnail + audio + assembly steps")
    parser.add_argument("--skip-images",     action="store_true", help="Skip generate_images.py")
    parser.add_argument("--skip-audio",      action="store_true", help="Skip all generate_audio.py passes")
    parser.add_argument("--skip-subtitles",  action="store_true", help="Skip generate_subtitles.py")
    parser.add_argument("--skip-assembly",   action="store_true", help="Skip assemble_video.py")
    parser.add_argument("--skip-shorts",     action="store_true", help="Skip generate_shorts.py")
    parser.add_argument("--skip-upload",     action="store_true", help="Skip automatic YouTube upload")
    parser.add_argument("--skip-thumbnail",  action="store_true", help="Skip generate_thumbnail.py")
    parser.add_argument("--workers",         type=int, default=4, help="Parallel workers for assembly stage 1")
    args = parser.parse_args()

    # ── Preflight ──────────────────────────────────────────────────────────────
    excel = find_excel(args.episode)
    ep_num = get_ep_num(excel)
    ep_flag = ["--episode", str(ep_num)]

    print(f"\n{'═'*60}")
    print(f"  THE LAST SIGNAL — PIPELINE ORCHESTRATOR")
    print(f"  Episode {ep_num:02d}  |  {excel}")
    print(f"{'═'*60}")

    # FAL_KEY is only needed for Step 1 (Flux Schnell image generation via fal.ai) —
    # audio now runs entirely locally (Kokoro) / free (Edge TTS).
    if not os.environ.get("FAL_KEY") and not args.skip_images:
        sys.exit("❌  FAL_KEY not set.\n    Run: set FAL_KEY=your_key_here")

    # ── STEP 1 — Images ────────────────────────────────────────────────────────
    if not args.skip_images:
        img_cmd = ["python", "generate_images.py"] + ep_flag
        if args.resume:
            img_cmd.append("--resume")
        run("Step 1 — Generate images", img_cmd)
    else:
        print("\n⏭️   Skipping Step 1 — generate_images.py")

    # ── STEP 1b — Thumbnail ───────────────────────────────────────────────────
    if not args.skip_thumbnail:
        thumb_cmd = ["python", "generate_thumbnail.py"] + ep_flag
        if args.resume:
            thumb_cmd.append("--resume")
        run("Step 1b — Generate thumbnail", thumb_cmd, abort_on_failure=False)
    else:
        print("\n⏭️   Skipping Step 1b — generate_thumbnail.py")

    # ── STEP 2 — Narration (Kokoro) ───────────────────────────────────────────
    if not args.skip_audio:
        narr_cmd = ["python", "generate_audio.py", "--narration-only"] + ep_flag
        if args.resume:
            narr_cmd.append("--resume")
        run("Step 2 — Narration (Kokoro)", narr_cmd)

        # ── STEP 3 — Side characters (Kokoro) ─────────────────────────────────
        side_cmd = ["python", "generate_audio.py", "--sidechars-only"] + ep_flag
        if args.resume:
            side_cmd.append("--resume")
        run("Step 3 — Side characters (Kokoro)", side_cmd)
    else:
        print("\n⏭️   Skipping Steps 2–3 — generate_audio.py")

    # ── STEP 4 — Subtitles ─────────────────────────────────────────────────────
    if not args.skip_subtitles:
        run(
            "Step 4a — Subtitles (estimate)",
            ["python", "generate_subtitles.py"] + ep_flag
        )
        run(
            "Step 4b — Subtitles (refine against WAVs)",
            ["python", "generate_subtitles.py", "--refine"] + ep_flag,
            abort_on_failure=False
        )
    else:
        print("\n⏭️   Skipping Step 4 — generate_subtitles.py")

    # ── STEP 5 — Assembly ──────────────────────────────────────────────────────
    if not args.skip_assembly:
        pad_needed = needs_padding(ep_num)

        assembly_cmd = ["python", "assemble_video.py", "--workers", str(args.workers)] + ep_flag

        if pad_needed:
            run("Step 5a — Pad images", ["python", "pad_images.py"] + ep_flag)
            still_needs = needs_padding(ep_num)
            if still_needs:
                print("❌  Padding ran but audio is still longer. Check pad_images.py output.")
                sys.exit(1)

            # OPTIMIZATION: Ensure we don't re-render the first batch of clips if padding was required
            assembly_cmd.append("--resume")
        elif args.resume:
            assembly_cmd.append("--resume")

        run(
            "Step 5b — Assemble video (all stages)",
            assembly_cmd
        )
    else:
        print("\n⏭️   Skipping Step 5 — assemble_video.py")

    # ── STEP 6 — Shorts ───────────────────────────────────────────────────────
    if not args.skip_shorts:
        run("Step 6 — Generate Shorts", ["python", "generate_shorts.py"] + ep_flag)
    else:
        print("\n⏭️   Skipping Step 6 — generate_shorts.py")

    # ── STEP 7 — Upload & Schedule ────────────────────────────────────────────
    if not args.skip_upload:
        upload_cmd = ["python", "uploader.py", "--episode", str(ep_num)]
        run("Step 7 — Upload & Schedule on YouTube", upload_cmd)
    else:
        print("\n⏭️   Skipping Step 7 — uploader.py")


    # ── Done ──────────────────────────────────────────────────────────────────
    ep = f"EP{ep_num:02d}"
    print(f"\n{'═'*60}")
    print(f"  🎬  PIPELINE COMPLETE & SCHEDULED — Episode {ep_num:02d}")
    print(f"{'═'*60}")
    print(f"\n  Main video  : Scheduled for next Friday at 6:00 PM IST")
    print(f"  Shorts      : Scheduled for next available Mon-Fri at 6:00 AM IST")
    print(f"  Subtitles   : {ep}_TheLastSignal.srt (Auto-upload not supported by YT API, add manually if needed)")
    print(f"  Thumbnail   : {ep}_Thumbnail.png (set manually in YouTube Studio — API upload not wired up)\n")


if __name__ == "__main__":
    main()