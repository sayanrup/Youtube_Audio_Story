# The Last Signal — Automated YouTube Pipeline

An end-to-end, mostly-hands-off pipeline that turns an episode outline into a fully
produced YouTube video (long-form + Shorts) for **The Last Signal**, a narrated
story/horror channel: story generation, images, narration, subtitles, video
assembly, thumbnail, and upload.

## Pipeline overview

`main.py` orchestrates every step in order for one episode, driven by an
`EP##_TheLastSignal.xlsx` workbook:

| Step | Script | What it does |
|---|---|---|
| 0 | `script.py` | Generates the episode script (outline → scenes → enhance → SEO/thumbnail copy) via OpenRouter LLMs, writes it into the Excel workbook |
| 1 | `generate_images.py` | Generates scene images via fal.ai Flux Schnell |
| 2 | `generate_thumbnail.py` | Generates + composites the video thumbnail (Flux Schnell background + Pillow text overlay) |
| 3 | `generate_audio.py` | Generates narration + side-character audio locally via Kokoro TTS |
| 4 | `generate_subtitles.py` | Generates `.srt` (YouTube upload) and `.ass` (burned-in) subtitles |
| 5 | `assemble_video.py` | Stitches images (Ken Burns + xfade), audio, color grade, and burned subtitles into the final MP4 via FFmpeg |
| 6 | `generate_shorts.py` | Cuts one 9:16 YouTube Short per scene |
| 7 | `uploader.py` | Uploads Shorts to YouTube as private/scheduled with generated SEO titles + hashtags |

Supporting scripts:
- `kokoro_worker.py` — standalone TTS synthesis worker, runs under the isolated
  `kokoro_env/` Python 3.11 venv (`kokoro-onnx` requires `>=3.10,<3.14`)
- `test_kokoro_voices.py` — auditions every available Kokoro voice on one script chunk
- `pad_images.py` — fills an audio/video length gap by cycling existing images (zero API cost)

See [HANDOFF.md](HANDOFF.md) for a detailed changelog of recent pipeline fixes and
design decisions.

## Prerequisites

- Python 3.14 for the main pipeline; Python 3.11 in a separate venv for Kokoro TTS
- [FFmpeg](https://ffmpeg.org/) on `PATH`
- `OPENROUTER_API_KEY` environment variable (script generation)
- `FAL_KEY` environment variable (Flux Schnell images + thumbnail)
- Kokoro TTS set up locally:
  - `kokoro_env/` — isolated Python 3.11 venv with `kokoro-onnx` + `soundfile`
  - `kokoro_models/kokoro-v1.0.int8.onnx` + `voices-v1.0.bin`, downloaded from
    [`thewh1teagle/kokoro-onnx`](https://github.com/thewh1teagle/kokoro-onnx) releases
- A Google Cloud OAuth client for YouTube upload — place it at `client_secret.json`
  (repo root) and `pipeline/client_secret.json`; the first upload run will write
  `pipeline/tokens/token.json`. **These files are gitignored and must never be
  committed.**

## Usage

```
python main.py                     # full run, fully automated
python main.py --episode 5         # specify episode number
python main.py --resume            # resume images/thumbnail/audio/assembly steps
python main.py --skip-images       # skip image generation (already done)
python main.py --skip-thumbnail    # skip thumbnail generation
python main.py --skip-audio        # skip all audio generation
python main.py --skip-subtitles    # skip subtitle generation
python main.py --skip-assembly     # skip video assembly
python main.py --skip-shorts       # skip Shorts generation
python main.py --skip-upload       # skip automatic YouTube upload
python main.py --workers 4         # parallel workers for assembly stage 1
```

## Repository layout

```
excel/           per-episode EP##_TheLastSignal.xlsx workbooks (script, prompts, SEO)
fonts/           Anton-Regular.ttf, used for thumbnail text overlay
pipeline/        OAuth credentials + tokens (gitignored, not tracked)
kokoro_env/      isolated Python 3.11 venv for Kokoro TTS (gitignored, not tracked)
kokoro_models/   Kokoro ONNX model weights (gitignored, not tracked)
shorts/          generated Shorts output (gitignored, not tracked)
voice_test/      Kokoro voice audition output (gitignored, not tracked)
```

Generated media, model weights, virtual environments, and credentials are not
tracked in git — see `.gitignore`. Re-run the relevant pipeline step (or follow the
Prerequisites section above) to regenerate them locally.
