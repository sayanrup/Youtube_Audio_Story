# The Last Signal — Session Handoff Notes

Summary of everything changed in this session, in rough chronological order. Covers
`script.py`, `uploader.py`, `main.py`, `generate_audio.py`, `generate_subtitles.py`,
`assemble_video.py`, `generate_shorts.py`, and the new local Kokoro setup.

## 1. Core pipeline bug fixes (script.py)

- **Outline crash fixed**: `run_generator()` used to crash with `TypeError: 'NoneType' object
  is not subscriptable` if outline generation failed. Now retries the outline call up to 3
  times, validates the result actually has a `"scenes"` key, and aborts cleanly (with a saved
  checkpoint) if it still fails — no more crash.
- **JSON parsing hardened** in `call_llm()`: strips ` ```json ` fences before giving up, and now
  retries the *whole request* on JSON parse failure instead of just returning `None` on the
  first bad response.
- **`max_tokens` tuned per call type** (was an unset default of 4096 across every call, which is
  what caused an early "insufficient credits" crash from OpenRouter reserving budget for way
  more tokens than needed). Now: cold open (removed, see below), image prompts 400, outline
  2000, scene gen/enhance 1800, memory map 800 (raised from 400 — see item below), SEO 1400,
  thumbnail 600.
- **Cost tracking fixed**: was manually recomputing cost from a local price table (which had
  gone stale). Now uses OpenRouter's authoritative `usage.cost` field directly, falling back to
  manual calc only if a response is ever missing it.
- **Memory-map truncation bug**: `permanent_losses` grows every scene, so the fixed 400-token
  cap on the memory-map JSON update started truncating (and failing to parse) by scenes 7-8.
  Raised to 800.
- **Stale print labels fixed**: SEO/thumbnail generation prints used to hardcode
  `"(Gemini Flash Lite)"` regardless of which model was actually selected. Added
  `model_name_for_id()` helper so the prints always reflect the real selected model.

## 2. Model roster (`MODELS` dict in script.py)

All 6 entries' pricing corrected to match OpenRouter's live catalog (several were stale/wrong).
Current roster and defaults:

| Step | Model | Slot |
|---|---|---|
| Outline | Qwen 2.5 72B | 3 |
| Scene gen | DeepSeek V3 | 5 |
| Enhance | GLM-4.6 | 2 |
| Image prompts | Qwen 2.5 72B | 3 |
| Memory (fixed) | GPT-4o mini | — |
| SEO/Thumbnail | **Gemini 2.5 Flash** | 1 |

Notable churn: slot 6 went Claude Sonnet (broken model ID) → Haiku 4.5 → Mistral Medium 3
(current). Slot 1 went Gemini Flash Lite → **Perplexity Sonar → reverted back to Gemini 2.5
Flash** after Perplexity's `response_format: json_object` support proved unreliable via
OpenRouter and caused every SEO/thumbnail call to fail with "Provider returned error." Slot 2
went Kimi K2 (kept erroring) → GLM-4.6.

## 3. Story/prompt quality

- **First-person POV locked** across cold open (since removed) → scene gen → enhance, to match
  the "I survived..." SEO title convention (previously drifted into 2nd-person hook → 3rd-person
  "explainer" voice, a real tonal inconsistency).
- Film/game references now occasional + generic instead of mandatory every scene (repetition +
  copyright risk).
- Added advertiser-friendly guardrails (no profanity/graphic gore) and US-market conventions
  (imperial units, USD, American idiom) to cold open/scene-gen/enhance prompts.
- **Runtime expanded ~30min → 35-45min**: per-scene target 550-650 → 750-900 words, total
  5,000-6,000 → 6,000-7,200 words. Enhance pass explicitly forbidden from shortening (must be
  ≥ input word count). Raised the enhance-acceptance floor 400→550 words so an under-length
  enhanced pass doesn't silently replace a good original.
- **Markdown/header-leak stripping**: `strip_meta_commentary()` now strips inline
  `**bold**`/`*italic*` markers and isolated `Day N` header lines that were leaking into
  narration text despite prompt instructions — real output was observed with a literal
  `**Day 1**` markdown header and inline-quoted side-character dialogue not using the
  `[NAME]: ...` bracket format (so that dialogue plays in the narrator's voice, not the
  character's assigned voice — noted but not code-fixed, since it's a model-output issue).

## 4. SEO

- Added a dedicated `tags` field (YouTube's actual Tags box, ~480 char budget, broad + long-tail
  + generic adjacent-style terms) — separate from the `keywords` field used in the description.
- Added a primary-keyword placement rule (title + first sentence + 2-3× naturally in body).
- Hook sentence capped at 125 characters (YouTube's "...more" truncation point).
- Added a chapter/timestamp scaffold built in Python from real scene names (zero extra LLM
  tokens), appended to the description.

## 5. uploader.py fixes

- **Real bug**: tag-length capping used `tags[:500]` — slicing the *list* to 500 items, not
  budgeting to YouTube's actual 500-*character* cumulative limit. Combined with the new `tags`
  field being longer/more descriptive, this caused every Shorts upload to fail with
  `invalidTags`. Fixed via new `cap_tags_for_youtube()` — real character-budget enforcement,
  strips `<`/`>`/leading `#`/stray quotes, drops anomalously long single "tags" (leaked
  instruction text).
- Fixed `load_seo_metadata()` to actually read the new dedicated `tags` field (it was falling
  back to `keywords`, which was never designed as YouTube Tags content).
- Added a debug print of the final tag list + character count right before upload, for
  diagnosing any future tag-related failures without guessing.

## 6. Cold open removed entirely — episode now starts at Scene 1

Removed from **6 files**: `script.py` (`generate_cold_open()`, `generate_zone1_image_prompts()`,
`COLD_OPEN_*` constants, checkpoint state), `main.py` (Step 2 + review pause; steps renumbered
2-7), `generate_audio.py` (`process_cold_open()`, `--coldopen-only`/`--dry-run` flags),
`generate_subtitles.py` (dead Scene-00 WAV branch), `assemble_video.py` (cold-open audio source
in `stage0()`), `generate_shorts.py` (`ColdOpen.wav`/Zone-1 handling, `--image-offset` default
6→1).

**Consequence**: Zone 1 (5 images built specifically from cold-open text) is gone too — total
images per episode dropped from 13 → 8 (Zone 2 only, one per scene). Not yet revisited: Scene 1
doesn't inherit any of the old cold-open's specific hook craft (2nd-person sensory hook, dread
before name reveal) — it just uses the same generic per-scene prompt as scenes 2-8. Worth
revisiting if retention on the first 15 seconds matters.

## 7. Kokoro TTS moved from fal.ai to local

- Installed Python 3.11 alongside the existing 3.14 (`kokoro-onnx` requires `<3.14`, `>=3.10`).
- New isolated venv `kokoro_env/` with `kokoro-onnx` + `soundfile` installed.
- Downloaded `kokoro_models/kokoro-v1.0.int8.onnx` (88MB, quantized — chosen for speed since the
  user plans to scale to ~1-hour episodes) + `voices-v1.0.bin` (includes `am_michael` plus 25
  other voices, in case of future voice experiments) from `thewh1teagle/kokoro-onnx`'s GitHub
  release.
- New `kokoro_worker.py` — standalone script that runs **only** under `kokoro_env/`'s Python,
  takes `--text-file/--voice/--speed/--out`, synthesizes, writes the WAV.
- `generate_audio.py`'s `call_kokoro()` rewritten to `subprocess`-call the worker instead of
  `fal_client.run()` — same `bool` return / "writes WAV to output_path" contract preserved, so
  `process_cold_open()`/`process_narration()` needed no changes (cold open since removed anyway).
  Dead fal.ai code (`download_url()`, `import fal_client`, old model constants) removed.
- `FAL_KEY` is no longer required for audio at all — `main.py`'s check now correctly gates only
  on the images step (`generate_images.py`, which still legitimately needs fal.ai for Flux
  Schnell).
- Verified end-to-end: standalone worker test + direct `call_kokoro()` call through the real
  pipeline code both produced valid 24kHz WAVs with the correct voice.

## 8. Not implemented — plan rejected

A large follow-up ask (move Flux Schnell image gen to local too, generate 5 images/scene instead
of 1 with per-scene audio-duration/5 timing, automate long-video YouTube upload, and a daily
hands-off routine) was researched and planned, but **the plan was rejected before implementation
— nothing in this section has been built**:

- Research found the laptop's GPU (RTX 3050 Laptop, 4GB VRAM) is below Flux Schnell's practical
  floor (sources explicitly flag that VRAM tier as not viable even with heavy quantization) — if
  local Flux comes up again, this constraint is still real and needs re-deciding.
  User's answer *for that plan* was to stay hosted on fal.ai for images.
- Confirmed Claude's cloud routine/remote-trigger mechanism can't reach this laptop's local GPU/
  Kokoro venv/ffmpeg/files — a "daily automated routine" would need either local Windows Task
  Scheduler (user's stated preference in that discussion) or a much bigger cloud migration.
- Confirmed `uploader.py` is Shorts-only today — `main.py`'s "Main video: Scheduled for next
  Friday..." line is a bare print statement with zero implementation behind it. Long-form video
  upload has never been built.
- `assemble_video.py` currently uses a fixed `CLIP_DURATION = 20.0` seconds per image regardless
  of scene — restructuring to variable per-scene duration (audio_duration / images-per-scene)
  would touch `render_clip()`, `build_xfade_chain()`, and retire `pad_images.py`'s padding logic
  entirely (since exact per-scene duration matching would make video/audio length equal by
  construction).

If this direction gets picked back up, re-open the discussion rather than assuming the plan
above still reflects current intent — it was written against one specific framing that was
rejected.
