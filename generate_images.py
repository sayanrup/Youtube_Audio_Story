#!/usr/bin/env python3
"""
generate_images.py — The Last Signal Pipeline
Reads Image Prompts sheet from EP##_TheLastSignal.xlsx
Generates images via fal.ai Flux Schnell → saves to ep##_images/

Usage:
    python generate_images.py                  # full run
    python generate_images.py --dry-run        # first 3 images only (verify style + API)
    python generate_images.py --resume         # skip rows already DONE
    python generate_images.py --episode 4      # specify episode number explicitly

Install:
    pip install fal-client openpyxl requests
    set FAL_KEY=your_key_here
"""

import os, sys, time, argparse, glob, re
from pathlib import Path
import fal_client
import requests
import openpyxl

# ── Config ─────────────────────────────────────────────────────────────────────
MODEL       = "fal-ai/flux/schnell"
IMAGE_SIZE  = {"width": 1024, "height": 576}
NUM_STEPS   = 4
MAX_RETRIES = 3
RETRY_DELAY = 2   # seconds (doubled each retry)

# ── Helpers ────────────────────────────────────────────────────────────────────
def find_excel(episode_num=None):
    if episode_num:
        pattern = f"EP{episode_num:02d}_TheLastSignal.xlsx"
        matches = glob.glob(pattern)
        if not matches:
            sys.exit(f"❌  {pattern} not found in current directory.")
    else:
        matches = glob.glob("EP*_TheLastSignal.xlsx")
        if not matches:
            sys.exit("❌  No EP*_TheLastSignal.xlsx found in current directory.")
    if len(matches) > 1:
        print(f"⚠️   Multiple Excel files found — using: {matches[0]}")
    return matches[0]

def get_episode_num(filename):
    m = re.search(r'EP(\d+)', Path(filename).name)
    return int(m.group(1)) if m else 1

def save_workbook_safely(wb, excel_path):
    """Save the workbook, retrying if the file is locked (e.g. open in Excel)
    instead of crashing the whole run over a transient file lock — every
    image generated so far would otherwise be wasted."""
    while True:
        try:
            wb.save(excel_path)
            return
        except PermissionError:
            print(f"\n❌  PERMISSION ERROR: Could not save '{excel_path}'.")
            print("    ⚠️  File is likely open in Excel or locked by another program.")
            input("    👉  Close the file and press ENTER to retry...")

def col_index(headers, name):
    if name not in headers:
        sys.exit(f"❌  Column '{name}' not found in Image Prompts sheet. Check Excel structure.")
    return headers[name]

def generate_image(prompt, output_path):
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            result = fal_client.run(
                MODEL,
                arguments={
                    "prompt":               prompt,
                    "image_size":           IMAGE_SIZE,
                    "num_inference_steps":  NUM_STEPS,
                }
            )
            url = result["images"][0]["url"]
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            with open(output_path, "wb") as f:
                f.write(r.content)
            return True
        except Exception as e:
            print(f"    ⚠️  Attempt {attempt}/{MAX_RETRIES} failed: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY * attempt)
    return False

# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Generate images for The Last Signal episode")
    parser.add_argument("--dry-run",  action="store_true", help="Generate first 3 images only")
    parser.add_argument("--resume",   action="store_true", help="Skip rows already marked DONE")
    parser.add_argument("--episode",  type=int,            help="Episode number (e.g. 4)")
    args = parser.parse_args()

    if not os.environ.get("FAL_KEY"):
        sys.exit("❌  FAL_KEY environment variable not set.\n    Run: set FAL_KEY=your_key_here")

    excel_path = find_excel(args.episode)
    ep_num     = get_episode_num(excel_path)
    out_dir    = Path(f"ep{ep_num:02d}_images")
    out_dir.mkdir(exist_ok=True)

    print(f"📂  Episode {ep_num:02d} — reading: {excel_path}")
    print(f"📁  Output folder: {out_dir}/")

    wb = openpyxl.load_workbook(excel_path)
    if "Image Prompts" not in wb.sheetnames:
        sys.exit("❌  Sheet 'Image Prompts' not found in Excel file.")
    ws = wb["Image Prompts"]

    # Build header map from row 1
    headers = {}
    for cell in ws[1]:
        if cell.value:
            headers[str(cell.value).strip()] = cell.column - 1  # 0-based index

    idx_num    = col_index(headers, "Image#")
    idx_prompt = col_index(headers, "Prompt")
    idx_status = col_index(headers, "Status")
    idx_path   = headers.get("Filepath", None)

    all_rows = [row for row in ws.iter_rows(min_row=2) if row[idx_prompt].value]

    if args.dry_run:
        all_rows = all_rows[:3]
        print(f"\n🔍  DRY RUN — processing first 3 images only\n")
    else:
        print(f"\n🎨  Processing {len(all_rows)} images\n")

    done = 0
    failed = 0
    skipped = 0

    for row in all_rows:
        img_num = row[idx_num].value
        prompt  = str(row[idx_prompt].value).strip()
        status  = str(row[idx_status].value or "TODO").strip().upper()

        if args.resume and status == "DONE":
            print(f"  ⏭️   Image {img_num} — already DONE, skipping")
            skipped += 1
            continue

        out_path = out_dir / f"{img_num}.png"
        print(f"🎨  Image {img_num} — generating...")
        print(f"    Prompt: {prompt[:80]}{'...' if len(prompt) > 80 else ''}")

        success = generate_image(prompt, str(out_path))

        if success:
            row[idx_status].value = "DONE"
            if idx_path is not None:
                row[idx_path].value = str(out_path)
            save_workbook_safely(wb, excel_path)
            done += 1
            print(f"    ✅  Saved → {out_path}\n")
        else:
            row[idx_status].value = "FAILED"
            save_workbook_safely(wb, excel_path)
            failed += 1
            print(f"    ❌  FAILED after {MAX_RETRIES} attempts — marked FAILED in Excel\n")

        time.sleep(0.3)   # brief pause between API calls

    print("─" * 60)
    print(f"✅  Done  — {done} generated | {failed} failed | {skipped} skipped")
    print(f"📁  Images → {out_dir}/")
    if failed:
        print(f"⚠️   Reset FAILED rows to TODO in Excel, then re-run with --resume")

if __name__ == "__main__":
    main()
