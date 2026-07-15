#!/usr/bin/env python3
"""
kokoro_worker.py — The Last Signal Pipeline
Standalone TTS synthesis worker. Runs ONLY under the kokoro_env/ Python 3.11 venv
(kokoro-onnx requires Python >=3.10,<3.14 — this project's main pipeline runs on 3.14).

Invoked via subprocess from generate_audio.py's call_kokoro(). Not meant to be run
directly except for manual testing.

Usage:
    kokoro_env\\Scripts\\python.exe kokoro_worker.py --text-file text.txt --voice am_michael --speed 0.96 --out output.wav
"""

import sys
import argparse
from pathlib import Path

from kokoro_onnx import Kokoro
import soundfile as sf

MODEL_PATH  = Path(__file__).parent / "kokoro_models" / "kokoro-v1.0.int8.onnx"
VOICES_PATH = Path(__file__).parent / "kokoro_models" / "voices-v1.0.bin"


def main():
    parser = argparse.ArgumentParser(description="Synthesize speech with local Kokoro")
    parser.add_argument("--text-file", required=True, help="Path to a UTF-8 text file containing the prose to synthesize")
    parser.add_argument("--voice", required=True)
    parser.add_argument("--speed", type=float, required=True)
    parser.add_argument("--out", required=True, help="Output WAV path")
    args = parser.parse_args()

    if not MODEL_PATH.exists() or not VOICES_PATH.exists():
        print(f"ERROR: model files not found at {MODEL_PATH} / {VOICES_PATH}", file=sys.stderr)
        sys.exit(1)

    text = Path(args.text_file).read_text(encoding="utf-8")

    try:
        kokoro = Kokoro(str(MODEL_PATH), str(VOICES_PATH))
        samples, sample_rate = kokoro.create(text, voice=args.voice, speed=args.speed, lang="en-us")
        sf.write(args.out, samples, sample_rate)
    except Exception as e:
        print(f"ERROR: Kokoro synthesis failed: {e}", file=sys.stderr)
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
