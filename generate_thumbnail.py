#!/usr/bin/env python3
"""
generate_thumbnail.py — The Last Signal Pipeline
Reads the Thumbnail sheet from EP##_TheLastSignal.xlsx, generates a single
background scene via fal.ai Flux Schnell, then overlays the genre label +
story title with Pillow.

Flux Schnell can't reliably render legible text or compose a strict
multi-panel layout, so the background prompt asks for ONE wide establishing
shot with no text baked in — all text is added afterward as a Pillow overlay,
the same approach already proven in the zodiac project's generate_video.py.

Usage:
    python generate_thumbnail.py                  # auto-detect episode
    python generate_thumbnail.py --episode 17
    python generate_thumbnail.py --resume         # skip if EP##_Thumbnail.png already exists

Install:
    pip install fal-client requests openpyxl Pillow
    set FAL_KEY=your_key_here
"""

import os
import sys
import glob
import re
import time
import argparse
import textwrap
from pathlib import Path

import requests
import fal_client
import openpyxl
from PIL import Image, ImageDraw, ImageFont

# ── Config ─────────────────────────────────────────────────────────────────────
MODEL       = "fal-ai/flux/schnell"
IMAGE_SIZE  = {"width": 1280, "height": 720}   # standard YouTube thumbnail resolution
NUM_STEPS   = 4
MAX_RETRIES = 3
RETRY_DELAY = 2

FONT_DIR  = Path(__file__).parent / "fonts"
# Anton — bold condensed impact font, free on Google Fonts, matches the
# "movie poster" horror-thumbnail look (genre label + title text).
FONT_URL  = "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf"
FONT_PATH = FONT_DIR / "Anton-Regular.ttf"

RED   = (214, 39, 39, 255)
WHITE = (245, 245, 245, 255)
BLACK = (0, 0, 0, 255)


# ── Excel helpers ──────────────────────────────────────────────────────────────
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


def load_thumbnail_data(excel_path):
    wb = openpyxl.load_workbook(excel_path)
    if "Thumbnail" not in wb.sheetnames:
        sys.exit("❌  Sheet 'Thumbnail' not found in Excel file.")
    ws = wb["Thumbnail"]

    data = {}
    for row in ws.iter_rows(min_row=1, values_only=True):
        if row[0] and row[1]:
            data[str(row[0]).strip()] = str(row[1]).strip()

    return {
        # Falls back to the old "ChatGPT Prompt" label for episodes generated
        # before script.py switched to the Flux-Schnell-friendly prompt.
        "flux_prompt": data.get("Flux Prompt", "") or data.get("ChatGPT Prompt", ""),
        "genre":       data.get("Text Line 1 — Genre", ""),
        "title_line2": data.get("Text Line 2 — Story", ""),
        "title_line3": data.get("Text Line 3 — Story cont.", ""),
    }


# ── Font ───────────────────────────────────────────────────────────────────────
def get_font(size):
    FONT_DIR.mkdir(exist_ok=True)
    if not FONT_PATH.exists():
        print(f"  📥  Downloading Anton-Regular.ttf ...")
        r = requests.get(FONT_URL, timeout=30)
        r.raise_for_status()
        FONT_PATH.write_bytes(r.content)
    return ImageFont.truetype(str(FONT_PATH), size)


# ── fal.ai background generation ────────────────────────────────────────────────
def generate_background(prompt, output_path):
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            result = fal_client.run(
                MODEL,
                arguments={
                    "prompt":              prompt + ", ultra detailed, 8K, no watermark, no text, no logo",
                    "image_size":          IMAGE_SIZE,
                    "num_inference_steps": NUM_STEPS,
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


# ── Pillow text overlay ──────────────────────────────────────────────────────────
def draw_text_with_shadow(draw, xy, text, font, fill, shadow_offset=4):
    x, y = xy
    draw.text((x + shadow_offset, y + shadow_offset), text, font=font, fill=BLACK)
    draw.text((x, y), text, font=font, fill=fill)


def compose_thumbnail(bg_path, genre, title_line2, title_line3, out_path):
    """
    Composite the genre label + story title over the Flux background.
    Background may not exactly match IMAGE_SIZE (Flux can snap to the nearest
    multiple-of-16), so it's normalized to IMAGE_SIZE first — same fix already
    needed for the zodiac project's Ken Burns clips.
    """
    W, H = IMAGE_SIZE["width"], IMAGE_SIZE["height"]

    img = Image.open(bg_path).convert("RGBA")
    if img.size != (W, H):
        src_w, src_h = img.size
        scale = max(W / src_w, H / src_h)
        img = img.resize((round(src_w * scale), round(src_h * scale)), Image.LANCZOS)
        left = (img.width - W) // 2
        top  = (img.height - H) // 2
        img = img.crop((left, top, left + W, top + H))

    # Dark gradient panel over the left ~60% so text stays legible over a busy photo.
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    panel_w = int(W * 0.62)
    panel_h = int(H * 0.62)
    for y in range(panel_h):
        alpha = int(190 * (1 - y / panel_h) ** 0.6)
        od.line([(0, y), (panel_w, y)], fill=(0, 0, 0, alpha))
    img = Image.alpha_composite(img, overlay)

    draw = ImageDraw.Draw(img)

    genre_font = get_font(int(H * 0.135))
    title_font = get_font(int(H * 0.09))

    x = int(W * 0.045)
    y = int(H * 0.06)

    genre_upper = (genre or "SURVIVAL HORROR").upper()
    for line in textwrap.wrap(genre_upper, width=11):
        draw_text_with_shadow(draw, (x, y), line, genre_font, RED)
        bbox = draw.textbbox((0, 0), line, font=genre_font)
        y += (bbox[3] - bbox[1]) + 8

    y += int(H * 0.035)

    title_text = " ".join(t for t in (title_line2, title_line3) if t).upper()
    for line in textwrap.wrap(title_text, width=17)[:3]:
        draw_text_with_shadow(draw, (x, y), line, title_font, WHITE)
        bbox = draw.textbbox((0, 0), line, font=title_font)
        y += (bbox[3] - bbox[1]) + 10

    # JPEG, not PNG — YouTube's thumbnail API caps uploads at 2MB, and a
    # photorealistic AI background compresses far worse as lossless PNG
    # (can easily exceed that cap) than as a high-quality JPEG.
    img.convert("RGB").save(out_path, format="JPEG", quality=92)


# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Generate a YouTube thumbnail for The Last Signal episode")
    parser.add_argument("--episode", type=int, help="Episode number (e.g. 17)")
    parser.add_argument("--resume",  action="store_true", help="Skip if the thumbnail already exists")
    args = parser.parse_args()

    if not os.environ.get("FAL_KEY"):
        sys.exit("❌  FAL_KEY environment variable not set.\n    Run: set FAL_KEY=your_key_here")

    excel_path = find_excel(args.episode)
    ep_num     = get_episode_num(excel_path)
    ep         = f"EP{ep_num:02d}"

    bg_path  = Path(f"{ep}_thumbnail_bg.png")
    out_path = Path(f"{ep}_Thumbnail.jpg")

    if args.resume and out_path.exists():
        print(f"⏭️   {out_path} already exists — skipping (omit --resume to regenerate)")
        return

    print(f"📂  Episode {ep_num:02d} — reading: {excel_path}")
    data = load_thumbnail_data(excel_path)

    if not data["flux_prompt"]:
        sys.exit("❌  No Flux Prompt found in the Thumbnail sheet. Re-run script.py or check the Excel.")

    print(f"🎨  Generating background ({IMAGE_SIZE['width']}x{IMAGE_SIZE['height']})...")
    if not generate_background(data["flux_prompt"], bg_path):
        sys.exit("❌  Background generation failed after retries.")
    print(f"    ✅  {bg_path}")

    print(f"✍️   Compositing text overlay...")
    print(f"    Genre : {data['genre']}")
    print(f"    Title : {(data['title_line2'] + ' ' + data['title_line3']).strip()}")
    compose_thumbnail(bg_path, data["genre"], data["title_line2"], data["title_line3"], out_path)

    print(f"\n✅  Thumbnail saved → {out_path}")
    print(f"    uploader.py sets this automatically on the long video via thumbnails().set().")


if __name__ == "__main__":
    main()
