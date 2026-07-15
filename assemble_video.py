#!/usr/bin/env python3
"""
assemble_video.py — The Last Signal Pipeline
Assembles final MP4 from images + audio + subtitles using FFmpeg.

Stage 0: Stitch all audio sources → EP##_audio_master.wav
Stage 1: Render Ken Burns clips per image → ep##_temp/
Stage 2: xfade chain + audio mix + colour grade + subtitle burn → EP##_TheLastSignal_HD.mp4

Usage:
    python assemble_video.py                    # full run (all stages)
    python assemble_video.py --dry-run          # check video vs audio length only
    python assemble_video.py --stage0           # audio stitching only
    python assemble_video.py --stage1           # Ken Burns clips only
    python assemble_video.py --stage2           # final assembly only
    python assemble_video.py --resume           # skip existing temp clips (stage1)
    python assemble_video.py --workers 4        # parallel workers for stage1
    python assemble_video.py --crf 23           # smaller file, slightly lower quality
    python assemble_video.py --no-subtitles     # skip subtitle burn (testing)
    python assemble_video.py --no-cleanup       # keep temp folder after finish
    python assemble_video.py --episode 4        # specify episode

Install:
    ffmpeg must be on PATH
    pip install openpyxl
"""

import os, sys, argparse, glob, re, shutil, subprocess, time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import openpyxl

# ── Video spec ─────────────────────────────────────────────────────────────────
WIDTH          = 1920
HEIGHT         = 1080
FPS            = 25
ZOOM_END       = 1.08           # 100% → 108% Ken Burns
CLIP_DURATION  = 20.0           # seconds per image
CROSSFADE      = 0.3            # seconds xfade between clips
FRAMES_PER_CLIP = int(FPS * CLIP_DURATION)   # 500

# Scaled dimensions for Ken Burns (must be even numbers)
SW = int(WIDTH  * ZOOM_END // 2 * 2)    # 2072
SH = int(HEIGHT * ZOOM_END // 2 * 2)    # 1166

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

def ffmpeg(*args, check=True, capture=True):
    cmd = ["ffmpeg", "-y", "-loglevel", "error"] + list(args)
    if capture:
        result = subprocess.run(cmd, capture_output=True, text=True)
    else:
        result = subprocess.run(cmd)
    if check and result.returncode != 0:
        err = result.stderr if capture else ""
        raise RuntimeError(f"FFmpeg error:\n{err}\nCommand: {' '.join(cmd)}")
    return result

def get_audio_duration(path):
    """Get duration of audio file in seconds using ffprobe."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True
    )
    try:
        return float(result.stdout.strip())
    except:
        return 0.0

def make_ken_burns_filter(n_frames=FRAMES_PER_CLIP - 1):
    """
    Scale+crop Ken Burns — NEVER use zoompan (640s/clip vs 30s/clip).
    Uses 'n' variable (frame number) NOT 'on' (zoompan-only variable).
    """
    cx = f"({SW}-{WIDTH})/2*(n/{n_frames})"
    cy = f"({SH}-{HEIGHT})/2*(n/{n_frames})"
    return (
        f"scale={SW}:{SH}:force_original_aspect_ratio=increase,"
        f"crop={SW}:{SH},"
        f"crop={WIDTH}:{HEIGHT}:x='{cx}':y='{cy}',"
        f"fps={FPS},"
        f"setsar=1,"
        f"format=yuv420p"
    )

def get_colour_grade_filter():
    """Saturation -15%, shadow lift, vignette."""
    return (
        "eq=saturation=0.85:gamma=1.05,"
        "curves=master='0/0.05 1/1',"     # shadow lift
        "vignette=angle=PI/4:mode=forward"
    )

# ── Stage 0 — Audio stitching ──────────────────────────────────────────────────
def stage0(ep, ep_num):
    print("\n── STAGE 0: Audio stitching ─────────────────────────────────────────")
    master_out = Path(f"{ep}_audio_master.wav")

    # Build list of audio sources in order — Scenes 01–08 + EndScreen
    sources = []
    scene_files = sorted(glob.glob(f"{ep}_Scene*.wav")) + glob.glob(f"{ep}_EndScreen.wav")
    for sf in scene_files:
        sources.append(("scene", Path(sf)))
        print(f"  ✅  {sf}")

    if not sources:
        sys.exit("❌  No audio WAV files found. Run generate_audio.py first.")

    concat_inputs = [str(path) for _, path in sources]

    # Stitch with ffmpeg concat filter
    inputs_args = []
    for f in concat_inputs:
        inputs_args += ["-i", f]
    n = len(concat_inputs)
    filter_str = "".join(f"[{i}:a]" for i in range(n)) + f"concat=n={n}:v=0:a=1[out]"

    print(f"\n  🔗  Stitching {len(sources)} audio sources → {master_out}")
    ffmpeg(*inputs_args,
           "-filter_complex", filter_str,
           "-map", "[out]",
           "-ar", "44100", "-ac", "1",
           str(master_out))

    duration = get_audio_duration(master_out)
    print(f"  ✅  {master_out}  ({duration:.1f}s / {duration/60:.1f} min)")
    return duration

# ── Stage 1 — Ken Burns clips ──────────────────────────────────────────────────
def render_clip(img_path, out_path, crf=18):
    """Render one 20-second Ken Burns clip from an image."""
    kb_filter = make_ken_burns_filter()
    ffmpeg(
        "-loop", "1",
        "-i", str(img_path),
        "-vf", kb_filter,
        "-t", str(CLIP_DURATION),
        "-c:v", "libx264",
        "-crf", str(crf),
        "-preset", "veryfast",
        "-pix_fmt", "yuv420p",
        "-r", str(FPS),
        str(out_path)
    )

def stage1(ep, ep_num, workers=4, resume=False, crf=18):
    print("\n── STAGE 1: Ken Burns clip rendering ────────────────────────────────")
    img_dir  = Path(f"ep{ep_num:02d}_images")
    temp_dir = Path(f"ep{ep_num:02d}_temp")
    temp_dir.mkdir(exist_ok=True)

    if not img_dir.exists():
        sys.exit(f"❌  Image folder not found: {img_dir}/\n    Run generate_images.py first.")

    images = sorted(img_dir.glob("*.png"), key=lambda p: int(re.sub(r'\D', '', p.stem) or 0))
    if not images:
        sys.exit(f"❌  No PNG images found in {img_dir}/")

    print(f"  📸  Found {len(images)} images → rendering with {workers} workers")
    print(f"  ⏱️   Estimated time: ~{len(images) * 30 // workers // 60} min")

    kb_filter = make_ken_burns_filter()
    tasks = []
    for img in images:
        out_clip = temp_dir / f"{img.stem}.mp4"
        if resume and out_clip.exists():
            print(f"  ⏭️   {img.stem}.mp4 exists — skipping")
            continue
        tasks.append((img, out_clip))

    if not tasks:
        print("  ✅  All clips already rendered (--resume)")
        return [temp_dir / f"{img.stem}.mp4" for img in images]

    done = 0
    failed = 0

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(render_clip, img, out, crf): (img, out) for img, out in tasks}
        for future in as_completed(futures):
            img, out = futures[future]
            try:
                future.result()
                done += 1
                print(f"  ✅  [{done}/{len(tasks)}] {out.name}")
            except Exception as e:
                failed += 1
                print(f"  ❌  FAILED: {img.name} — {e}")

    print(f"\n  ✅  Stage 1 complete — {done} clips | {failed} failed")
    if failed:
        sys.exit(f"❌  {failed} clips failed to render. Fix errors and re-run with --resume")

    return sorted(temp_dir.glob("*.mp4"), key=lambda p: int(re.sub(r'\D', '', p.stem) or 0))

# ── Stage 2 — Final assembly ───────────────────────────────────────────────────
def build_xfade_chain(num_clips):
    """Build ffmpeg filter_complex xfade chain for N clips."""
    if num_clips == 1:
        return "[0:v]", []

    filter_parts = []
    prev = "[0:v]"

    for i in range(1, num_clips):
        offset = round((i * CLIP_DURATION) - (CROSSFADE * i), 4)
        out_label = "[vfinal]" if i == num_clips - 1 else f"[xf{i}]"
        filter_parts.append(
            f"{prev}[{i}:v]xfade=transition=fade:duration={CROSSFADE}:offset={offset}{out_label}"
        )
        prev = out_label

    return "[vfinal]", filter_parts

def stage2(ep, ep_num, ass_path, no_subtitles=False, crf=18):
    print("\n── STAGE 2: Final assembly ───────────────────────────────────────────")
    temp_dir   = Path(f"ep{ep_num:02d}_temp")
    master_wav = Path(f"{ep}_audio_master.wav")
    output_mp4 = Path(f"{ep}_TheLastSignal_HD.mp4")

    if not master_wav.exists():
        sys.exit(f"❌  {master_wav} not found. Run --stage0 first.")

    clips = sorted(temp_dir.glob("*.mp4"), key=lambda p: int(re.sub(r'\D', '', p.stem) or 0))
    if not clips:
        sys.exit(f"❌  No temp clips in {temp_dir}/. Run --stage1 first.")

    print(f"  📼  {len(clips)} clips + {master_wav}")
    if ass_path and ass_path.exists() and not no_subtitles:
        print(f"  📝  Subtitles: {ass_path}")
    elif not no_subtitles:
        print(f"  ⚠️   {ass_path} not found — assembling without subtitles")
        no_subtitles = True

    # Build ffmpeg command
    inputs = []
    for clip in clips:
        inputs += ["-i", str(clip)]
    inputs += ["-i", str(master_wav)]

    num_clips   = len(clips)
    audio_idx   = num_clips       # audio stream index

    # xfade chain
    final_label, xfade_parts = build_xfade_chain(num_clips)

    # Colour grade
    colour_filter = get_colour_grade_filter()

    # Subtitle filter
    if not no_subtitles:
        # Escape path for FFmpeg subtitles filter (Windows backslash handling)
        ass_escaped = str(ass_path).replace("\\", "/").replace(":", "\\:")
        sub_filter  = f"subtitles={ass_escaped}"
        video_pipeline = f"{final_label}{colour_filter}[vgrade];[vgrade]{sub_filter}[vout]"
    else:
        video_pipeline = f"{final_label}{colour_filter}[vout]"

    # Full filter_complex with volume boost for Kokoro narration (50%)
    filter_parts_joined = ";".join(xfade_parts)
    if filter_parts_joined:
        full_filter = filter_parts_joined + ";" + video_pipeline
    else:
        # Single clip — no xfade needed
        full_filter = f"[0:v]{colour_filter}[vout]"
        if not no_subtitles:
            ass_escaped = str(ass_path).replace("\\", "/").replace(":", "\\:")
            full_filter = f"[0:v]{colour_filter}[vg];[vg]subtitles={ass_escaped}[vout]"
    
    # Add volume boost to audio stream in filter_complex
    full_filter = full_filter + f";[{audio_idx}:a]volume=2[aout]"

    print(f"\n  🎬  Encoding → {output_mp4}")
    print(f"  ⏱️   Estimated time: 20–40 minutes")

    ffmpeg(
        *inputs,
        "-filter_complex", full_filter,
        "-map", "[vout]",
        "-map", "[aout]",
        "-c:v", "libx264",
        "-crf", str(crf),
        "-preset", "slow",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        str(output_mp4),
        capture=False   # show progress
    )

    size_mb = output_mp4.stat().st_size / (1024 * 1024)
    print(f"\n  ✅  {output_mp4}  ({size_mb:.0f} MB)")
    return output_mp4

# ── Dry run — duration check ───────────────────────────────────────────────────
def dry_run(ep, ep_num):
    print("\n🔍  DRY RUN — checking video vs audio length\n")
    img_dir    = Path(f"ep{ep_num:02d}_images")
    master_wav = Path(f"{ep}_audio_master.wav")

    images = list(img_dir.glob("*.png")) if img_dir.exists() else []
    video_dur = len(images) * CLIP_DURATION
    audio_dur = get_audio_duration(master_wav) if master_wav.exists() else 0.0

    print(f"  📸  Images found:     {len(images)}")
    print(f"  ⏱️   Video length:     {video_dur:.1f}s  ({video_dur/60:.1f} min)")
    print(f"  🎵  Audio length:     {audio_dur:.1f}s  ({audio_dur/60:.1f} min)")
    print(f"  📊  Difference:       {abs(audio_dur - video_dur):.1f}s")

    if audio_dur > video_dur:
        extra_images = int((audio_dur - video_dur) / CLIP_DURATION) + 1
        print(f"\n  ⚠️   AUDIO IS LONGER — need {extra_images} more images")
        print(f"      Run: python pad_images.py  (then re-run --dry-run)")
    elif video_dur > audio_dur + 30:
        print(f"\n  ⚠️   VIDEO IS MUCH LONGER than audio (>{30}s gap)")
        print(f"      Check if all scene WAVs were generated correctly")
    else:
        print(f"\n  ✅  Lengths match — safe to assemble")

# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Assemble The Last Signal episode video")
    parser.add_argument("--dry-run",        action="store_true")
    parser.add_argument("--stage0",         action="store_true")
    parser.add_argument("--stage1",         action="store_true")
    parser.add_argument("--stage2",         action="store_true")
    parser.add_argument("--resume",         action="store_true")
    parser.add_argument("--workers",        type=int,  default=4)
    parser.add_argument("--crf",            type=int,  default=18)
    parser.add_argument("--no-subtitles",   action="store_true")
    parser.add_argument("--no-cleanup",     action="store_true")
    parser.add_argument("--episode",        type=int)
    args = parser.parse_args()

    if shutil.which("ffmpeg") is None:
        sys.exit("❌  ffmpeg not found on PATH. Install ffmpeg first.")
    if shutil.which("ffprobe") is None:
        sys.exit("❌  ffprobe not found on PATH. Install ffmpeg first.")

    excel_path = find_excel(args.episode)
    ep_num     = get_episode_num(excel_path)
    ep         = ep_prefix(ep_num)
    ass_path   = Path(f"{ep}_TheLastSignal.ass")

    print(f"📂  Episode {ep_num:02d}  |  Output: {ep}_TheLastSignal_HD.mp4")

    if args.dry_run:
        dry_run(ep, ep_num)
        return

    run_all = not (args.stage0 or args.stage1 or args.stage2)

    if run_all or args.stage0:
        stage0(ep, ep_num)

    if run_all or args.stage1:
        stage1(ep, ep_num, workers=args.workers, resume=args.resume, crf=args.crf)

    if run_all or args.stage2:
        output = stage2(ep, ep_num, ass_path, args.no_subtitles, args.crf)

        if not args.no_cleanup and (run_all or args.stage2):
            temp_dir = Path(f"ep{ep_num:02d}_temp")
            print(f"\n🧹  Cleaning up temp folder: {temp_dir}/")
            shutil.rmtree(temp_dir, ignore_errors=True)

    print(f"\n🎬  Assembly complete — upload {ep}_TheLastSignal_HD.mp4")
    print(f"📋  Upload {ep}_TheLastSignal.srt to YouTube Studio → Subtitles")
    print(f"📅  Schedule for Friday 2–5 PM IST")

if __name__ == "__main__":
    main()
