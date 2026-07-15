#!/usr/bin/env python3
"""
generate_shorts.py — The Last Signal Pipeline
Generates one 9:16 YouTube Short (30 sec) per scene.

Reads from the same directory as all other pipeline scripts:
  EP##_Scene01.wav ... EP##_Scene08.wav
  EP##_EndScreen.wav
  ep##_images/1.png ... 8.png

Output:
  shorts/short_scene_01.mp4
  ...

Usage:
    python generate_shorts.py                    # all scenes
    python generate_shorts.py --episode 5        # specify episode
    python generate_shorts.py --scenes 01 03      # specific scenes only
    python generate_shorts.py --dry-run          # print plan, no rendering

Image mapping (default):
    Scene 01 → image 1  (first Zone 2 image)
    Scene 02 → image 2
    ... and so on.
    Override the start with --image-offset N (default 1).

Requirements:
    ffmpeg on PATH
"""

import os, sys, re, glob, argparse, subprocess, tempfile
from pathlib import Path

# ── Config ─────────────────────────────────────────────────────────────────────
SHORT_DURATION = 30       # max seconds per short
VIDEO_W        = 1080
VIDEO_H        = 1920
FPS            = 24
CRF            = 20
KB_SCALE       = 1.08     # Ken Burns start zoom (pulls back to 1.0)
FADE_DUR       = 1.5      # audio fade-out seconds


# ── Helpers ────────────────────────────────────────────────────────────────────
def find_episode(episode_num=None):
    if episode_num:
        matches = glob.glob(f"EP{episode_num:02d}_TheLastSignal.xlsx")
    else:
        matches = glob.glob("EP*_TheLastSignal.xlsx")
    if not matches:
        sys.exit("❌  No EP*_TheLastSignal.xlsx found. Run from the Last Signal folder.")
    return matches[0]


def get_ep_num(filename):
    m = re.search(r'EP(\d+)', Path(filename).name)
    return int(m.group(1)) if m else 1


def ffprobe_duration(path):
    r = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def run_ffmpeg(args, label=""):
    cmd = ["ffmpeg", "-y", "-loglevel", "error"] + args
    print(f"    [ffmpeg] {label}")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"    ⚠️  stderr: {r.stderr[-400:]}")
    return r.returncode == 0


def find_image(img_dir, img_num):
    """Find image by number — tries .png, .jpg, .jpeg."""
    for ext in ("png", "jpg", "jpeg"):
        p = img_dir / f"{img_num}.{ext}"
        if p.exists():
            return p
    return None


def first_available_image(img_dir):
    for ext in ("png", "jpg", "jpeg"):
        imgs = sorted(img_dir.glob(f"*.{ext}"), key=lambda p: int(re.sub(r'\D', '', p.stem) or 0))
        if imgs:
            return imgs[0]
    return None


# ── Build one short ────────────────────────────────────────────────────────────
def build_short(scene_id, audio_path, img_path, out_path):
    """
    Render one 9:16 Short from a scene WAV and an image.
    Ken Burns: starts zoomed in (KB_SCALE) and slowly pulls back to 1.0.
    Uses scale+crop method — NOT zoompan (zoompan = 640s/clip).
    """
    total_dur = ffprobe_duration(audio_path)
    if total_dur <= 0:
        print(f"    ❌  Could not read duration from {audio_path.name}")
        return False

    use_dur = min(total_dur, SHORT_DURATION)
    fade_st = max(0.0, use_dur - FADE_DUR)
    n_frames = max(int(use_dur * FPS), 1)
    nf = n_frames - 1 if n_frames > 1 else 1

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        # Trim + fade audio
        trimmed = tmp / "trimmed.wav"
        ok = run_ffmpeg([
            "-i", str(audio_path),
            "-t", f"{use_dur:.3f}",
            "-af", f"afade=t=out:st={fade_st:.3f}:d={FADE_DUR}",
            str(trimmed)
        ], f"trim audio to {use_dur:.1f}s")
        if not ok:
            return False

        # Portrait crop from landscape image.
        # Scale source so height = 1920, width = ~3413, then center-crop to 1080 wide.
        # No animated Ken Burns — static crop is reliable for Shorts.
        vf = (
            "scale=-2:1920,"
            "crop=1080:1920:(iw-1080)/2:0,"
            "setsar=1,"
            "format=yuv420p"
        )

        ok = run_ffmpeg([
            "-loop", "1", "-framerate", str(FPS), "-i", str(img_path),
            "-i", str(trimmed),
            "-t", f"{use_dur:.3f}",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", str(CRF),
            "-c:a", "aac", "-b:a", "192k",
            "-pix_fmt", "yuv420p",
            "-shortest",
            str(out_path)
        ], f"render {out_path.name}")

    return ok and out_path.exists() and out_path.stat().st_size > 10_000


# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Generate YouTube Shorts for The Last Signal")
    parser.add_argument("--episode",      type=int,   help="Episode number (e.g. 5)")
    parser.add_argument("--scenes",       nargs="*",  help="Only process these scenes e.g. --scenes 00 01 03")
    parser.add_argument("--image-offset", type=int, default=1,
                        help="Image number for the first scene (default 1)")
    parser.add_argument("--dry-run",      action="store_true", help="Print plan only, no rendering")
    args = parser.parse_args()

    xlsx   = find_episode(args.episode)
    ep_num = get_ep_num(xlsx)
    ep     = f"EP{ep_num:02d}"

    img_dir   = Path(f"ep{ep_num:02d}_images")
    shorts_dir = Path("shorts")
    shorts_dir.mkdir(exist_ok=True)

    if not img_dir.exists():
        sys.exit(f"❌  Image folder not found: {img_dir}/\n    Run generate_images.py first.")

    print(f"\n📂  Episode {ep_num:02d}")
    print(f"🖼️   Images  : {img_dir}/")
    print(f"📁  Output  : {shorts_dir}/\n")

    # ── Discover scene audio files ─────────────────────────────────────────────
    # scene_id → audio Path
    # Expected files: EP05_Scene01.wav ... EP05_EndScreen.wav
    scene_audio = {}

    for wav in sorted(Path(".").glob(f"{ep}_Scene*.wav")):
        m = re.search(r'Scene(\d+)', wav.name)
        if m:
            scene_id = str(int(m.group(1))).zfill(2)
            scene_audio[scene_id] = wav

    end = Path(f"{ep}_EndScreen.wav")
    if end.exists():
        scene_audio["09"] = end

    if not scene_audio:
        sys.exit("❌  No scene WAV files found. Run generate_audio.py first.")

    print(f"🎵  Found audio for scenes: {sorted(scene_audio.keys())}")

    # ── Build image map ────────────────────────────────────────────────────────
    # Scene 01 → image_offset (default 1)
    # Scene 02 → image_offset + 1
    # ...
    image_map = {}
    for i, scene_id in enumerate(sorted(scene_audio.keys())):
        image_map[scene_id] = args.image_offset + i

    # ── Print plan ─────────────────────────────────────────────────────────────
    print(f"\n{'Scene':<8} {'Audio file':<30} {'Image':<10}")
    print("─" * 52)
    for scene_id in sorted(scene_audio.keys()):
        audio_name = scene_audio[scene_id].name
        img_num    = image_map.get(scene_id, "?")
        img_path   = find_image(img_dir, img_num) if isinstance(img_num, int) else None
        img_status = img_path.name if img_path else f"⚠️  {img_num}.png NOT FOUND"
        label      = "(end screen)" if scene_id == "09" else ""
        print(f"{scene_id:<8} {audio_name:<30} {img_status}  {label}")

    if args.dry_run:
        print("\n🔍  DRY RUN — no files rendered.")
        return

    # ── Render ─────────────────────────────────────────────────────────────────
    filter_scenes = set(args.scenes) if args.scenes else None
    ok_count = fail_count = 0

    for scene_id in sorted(scene_audio.keys()):
        if filter_scenes and scene_id not in filter_scenes:
            continue

        audio_path = scene_audio[scene_id]
        img_num    = image_map.get(scene_id)
        img_path   = find_image(img_dir, img_num) if img_num else None

        if not img_path:
            print(f"\n⚠️   Scene {scene_id} — image {img_num} not found, trying first available")
            img_path = first_available_image(img_dir)

        if not img_path:
            print(f"❌  Scene {scene_id} — no image available, skipping")
            fail_count += 1
            continue

        out_path = shorts_dir / f"short_scene_{scene_id}.mp4"

        dur = ffprobe_duration(audio_path)
        use = min(dur, SHORT_DURATION)
        print(f"\n── Scene {scene_id}  ({dur:.1f}s audio → {use:.1f}s short)")
        print(f"   Audio : {audio_path.name}")
        print(f"   Image : {img_path.name}")
        print(f"   Output: {out_path.name}")

        ok = build_short(scene_id, audio_path, img_path, out_path)

        if ok:
            mb = out_path.stat().st_size / 1_048_576
            print(f"   ✅  {out_path.name}  ({mb:.1f} MB)")
            ok_count += 1
        else:
            print(f"   ❌  FAILED")
            fail_count += 1

    print(f"\n{'─'*50}")
    print(f"✅  {ok_count} shorts built  |  ❌  {fail_count} failed")
    print(f"📁  {shorts_dir}/")


if __name__ == "__main__":
    main()
