import os
import json
import re
import requests
import pandas as pd
from datetime import datetime
import time

# ==========================================
# 1. CONFIGURATION & EXPERT MODELS
# ==========================================
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")

MODELS = {
    "1": {"name": "Gemini 2.5 Flash Lite (Fast & Cheap — SEO/JSON)", "id": "google/gemini-2.5-flash-lite", "in": 0.05, "out": 0.30},
    "2": {"name": "Kimi K2 (Emotional Enhancer & Humaniser)",         "id": "moonshotai/kimi-k2",           "in": 0.55, "out": 2.20},
    "3": {"name": "Qwen 2.5 72B (Outline, Image Prompts & Critic)",   "id": "qwen/qwen-2.5-72b-instruct",  "in": 0.35, "out": 0.40},
    "4": {"name": "GPT-4o mini (Logic & Controlled Rewrite)",         "id": "openai/gpt-4o-mini",           "in": 0.15, "out": 0.60},
    "5": {"name": "DeepSeek V3 (Best Long-Form Prose)",               "id": "deepseek/deepseek-chat",       "in": 0.27, "out": 1.10},
    "6": {"name": "Claude 4.6 Sonnet (Coding, Computer Use & Agents)", "id": "anthropic/claude-sonnet-4-6", "in": 3.00, "out": 15.00}
}

# Recommended defaults shown in the interactive menu (key = MODELS key above)
MODEL_DEFAULT_OUTLINE = "3"   # Qwen 2.5 72B
MODEL_DEFAULT_SCRIPT  = "5"   # DeepSeek V3
MODEL_DEFAULT_ENHANCE = "3"   # Qwen 2.5 72B  (swap to "2" for Kimi K2)
MODEL_DEFAULT_IMAGE   = "3"   # Qwen 2.5 72B — vivid creative prose
MODEL_DEFAULT_SEO     = "1"   # Gemini Flash Lite — structured JSON, cheap

CHECKPOINT_FILE = "last_signal_epic_checkpoint.json"

# Default TTS settings for main narration rows (Scenes 01–25 + end screen)
DEFAULT_CHARACTER = "NARRATOR"
DEFAULT_VOICE     = "am_michael"
DEFAULT_SPEED     = 0.96

# Cold open TTS settings — ElevenLabs, NOT Kokoro
COLD_OPEN_CHARACTER = "NARRATOR"
COLD_OPEN_VOICE     = "ELEVENLABS"   # ⚠ CRITICAL: cold open is ElevenLabs Turbo 2.5 (Adam voice)
COLD_OPEN_SPEED     = 1.0            # ElevenLabs handles pacing — speed param not used but kept for schema

# Side character Edge TTS voice pool — gender-matched, one voice per named character
# Key = character name (uppercase), Value = Edge TTS voice string
SIDE_CHARACTER_VOICES = {
    # Males
    "DEFAULT_MALE_YOUNG":  "en-US-ChristopherNeural",
    "DEFAULT_MALE_MID":    "en-US-GuyNeural",
    "DEFAULT_MALE_OLD":    "en-US-EricNeural",
    # Females
    "DEFAULT_FEMALE_YOUNG":"en-US-AriaNeural",
    "DEFAULT_FEMALE_MID":  "en-US-JennyNeural",
    "DEFAULT_FEMALE_OLD":  "en-US-MichelleNeural",
}
# Populated at runtime: maps character name → assigned Edge TTS voice
ASSIGNED_SIDE_VOICES = {}

# ==========================================
# 2. CORE MANAGER (DYNAMIC GENRE)
# ==========================================
class PipelineManager:
    def __init__(self, genre):
        self.total_cost = 0.0
        self.genre = genre.upper()
        self.state = {
            "theme": "",
            "outline": None,
            "story_rules": {
                "core_drive": f"{self.genre} Survival vs Inevitability",
                "tone": "Bleak, grounded, realistic—no cinematic heroism",
                "arc": "Confusion → Control → False Hope → Collapse → Acceptance",
                "stakes_rule": "Each scene must worsen survival odds"
            },
            "memory_map": {
                "health": "Physically exhausted, minor scrapes",
                "inventory": {"sidearm": "1 live round", "respirator": "70% filter"},
                "location": "Entry Point",
                "permanent_losses": []
            },
            "full_script_text": "",
            "scene_chunks": [],        # For Script sheet
            "image_prompts": [],       # For Image Prompts sheet
            "completed_scenes": 0
        }

    def save_checkpoint(self):
        with open(CHECKPOINT_FILE, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=4)
        print(f"💾 Checkpoint: {self.state['completed_scenes']}/25 Scenes Saved.")

    def load_checkpoint(self):
        if os.path.exists(CHECKPOINT_FILE):
            try:
                with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
                    self.state = json.load(f)
                # Migrate old checkpoints that predate new keys
                self.state.setdefault("image_prompts", [])
                self.state.setdefault("scene_chunks", [])
                self.state.setdefault("cold_open_done", False)
                return True
            except json.JSONDecodeError:
                print(f"⚠️ Checkpoint file is corrupted. Starting fresh.")
                return False
        return False

    def call_llm(self, model_id, system_prompt, user_prompt, is_json=False, retries=2):
        model_data = next((m for m in MODELS.values() if m["id"] == model_id), {"id": model_id, "in": 0.0, "out": 0.0})
        headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"}
        payload = {
            "model": model_data["id"],
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            "temperature": 0.75
        }
        if is_json:
            payload["response_format"] = {"type": "json_object"}

        for attempt in range(retries + 1):
            try:
                response = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=payload, timeout=240)
                res_data = response.json()

                if "choices" not in res_data:
                    print(f"❌ API Error (Attempt {attempt+1}): {res_data.get('error', {}).get('message', 'Unknown Error')}")
                    if attempt < retries:
                        time.sleep(3)
                        continue
                    return None

                usage = res_data.get("usage", {"prompt_tokens": 0, "completion_tokens": 0})
                self.total_cost += (usage["prompt_tokens"]/1e6 * model_data["in"]) + (usage["completion_tokens"]/1e6 * model_data["out"])

                content = res_data["choices"][0]["message"]["content"]

                if is_json:
                    try:
                        return json.loads(content)
                    except:
                        print("⚠️ JSON parse failed")
                        return None

                return content

            except Exception as e:
                print(f"⚠️ Connection Error (Attempt {attempt+1}) with {model_id}: {e}")
                if attempt < retries:
                    time.sleep(3)
                    continue
                return None
        return None

# ==========================================
# 3. TEXT CHUNKER (850-950 CHARS)
# ==========================================
def chunk_text(text, max_chars=950):
    if not text:
        return []

    sentences = re.split(r'(?<=[.!?])\s+', text.strip())
    chunks = []
    current_chunk = ""

    for s in sentences:
        if len(current_chunk) + len(s) + 1 <= max_chars:
            current_chunk += s + " "
        else:
            if current_chunk:
                chunks.append(current_chunk.strip())
            current_chunk = s.strip()

    if current_chunk:
        chunks.append(current_chunk.strip())

    return chunks


def strip_meta_commentary(text):
    """Remove LLM preamble/postamble lines like 'Scene 01 — expanded, 750 words'."""
    if not text:
        return text
    lines = text.strip().splitlines()
    clean = []
    skip_pattern = re.compile(
        r'^\s*(scene\s+\d+|expanded|enhanced|rewritten|word count|here\s+(is|are)|below\s+is'
        r'|---+|===+|\*\*\*+)',
        re.IGNORECASE
    )
    for line in lines:
        if skip_pattern.match(line):
            continue
        clean.append(line)
    return "\n".join(clean).strip()


def assign_side_voice(character_name, gender_hint="male", age_hint="mid"):
    """
    Assign a stable Edge TTS voice to a named side character.
    Reuses the same voice if the character appears again in this session.
    gender_hint: 'male' | 'female'
    age_hint:    'young' | 'mid' | 'old'
    """
    key = character_name.upper()
    if key in ASSIGNED_SIDE_VOICES:
        return ASSIGNED_SIDE_VOICES[key]

    pool_key = f"DEFAULT_{gender_hint.upper()}_{age_hint.upper()}"
    voice = SIDE_CHARACTER_VOICES.get(pool_key, "en-US-GuyNeural")

    # Avoid assigning the same voice to two different characters
    used = set(ASSIGNED_SIDE_VOICES.values())
    if voice in used:
        # Fall back through age variants for this gender
        for age in ["young", "mid", "old"]:
            alt = SIDE_CHARACTER_VOICES.get(f"DEFAULT_{gender_hint.upper()}_{age.upper()}")
            if alt and alt not in used:
                voice = alt
                break

    ASSIGNED_SIDE_VOICES[key] = voice
    return voice


def generate_cold_open(mgr, model_id):
    """
    Generate cold open — Scene 00.
    Single strict chunk: 800–900 chars, clean prose only (no Kokoro pacing tags).
    Voice: ELEVENLABS (not Kokoro). Character: NARRATOR.
    """
    print("\n>>> Generating Cold Open (Scene 00 | ELEVENLABS | 800-900 chars)...")
    prompt = f"""
Write a cold open for a {mgr.genre} horror audio story.
Theme: {mgr.state['theme']}

MANDATORY RULES:
- Second-person sensory hook as the FIRST sentence ("You are [location] when [sensory trigger]").
- Threat implied — NEVER stated directly. No genre labels in the text.
- Crowd silence or collective reaction amplifies dread — stronger than naming the threat.
- Protagonist name arrives near the END only — after the hook fully lands.
- After the name: one asset they have, one constraint they face.
- End on unresolved dread.
- Exactly ONE paragraph. Clean prose only. No blank lines, no ellipsis, no em-dash pacing.
- Hard character limit: minimum 800 characters, maximum 900 characters (count characters, not words).
- Output ONLY the paragraph text. Nothing else. No labels, no scene headers.
"""
    text = mgr.call_llm(model_id, "Ruthless Cinematic Novelist", prompt)
    if not text:
        return None
    text = strip_meta_commentary(text).strip()
    # Enforce hard char ceiling — truncate at last sentence boundary ≤ 900
    if len(text) > 900:
        truncated = text[:900]
        last_end = max(truncated.rfind('.'), truncated.rfind('!'), truncated.rfind('?'))
        text = truncated[:last_end + 1] if last_end > 700 else truncated
    return text

# ==========================================
# 5. IMAGE PROMPT GENERATOR — VIVID CINEMATIC
# ==========================================
# Style anchor appended to every single image prompt — never omit
IMAGE_STYLE_ANCHOR = (
    "cinematic photorealistic, dramatic natural lighting, high detail, "
    "film grain, shallow depth of field, apocalyptic atmosphere, 16:9, no text, no watermarks"
)

# Shot type distribution enforced across the episode
# We cycle through this list so consecutive images never share the same framing
SHOT_CYCLE = ["wide shot", "mid shot", "wide shot", "mid shot", "close-up", "wide shot", "mid shot", "POV shot", "close-up", "mid shot"]

def generate_image_prompt(mgr, scene_text, scene_number, scene_name, zone, image_index, shot_type, model_id):
    """
    Generate ONE vivid cinematic image prompt per scene.
    Three-layer composition: foreground / mid-ground / background.
    Lighting: cold hard for danger, warm soft for memory, cold blue for cold open.
    Protagonist description must appear when they are in frame.
    Style anchor always appended.
    """
    is_cold_open = (str(scene_number) == "00")
    lighting_note = (
        "cold blue or harsh artificial light — never warm tones, threat implied at the edges"
        if is_cold_open else
        "competing light sources — cool hard light for danger, warm soft for memory/flashback"
    )

    prompt = f"""
You are a cinematographer writing a Flux Schnell image generation prompt for a survival horror YouTube episode.

Scene: {scene_name} (Scene {scene_number})
Zone: {zone}
Required shot type: {shot_type}
Lighting requirement: {lighting_note}

Scene excerpt (first 600 chars for context):
{scene_text[:600]}

RULES — FOLLOW EXACTLY:
1. Three mandatory layers:
   - FOREGROUND: primary subject in sharp focus — name it specifically.
   - MID-GROUND: immediate action and environment — name it specifically.
   - BACKGROUND: world scale, atmosphere, threat implied at the edges — name it specifically.
2. Shot type must be {shot_type} — enforce this strictly in the composition.
3. Name competing light sources explicitly (e.g. "harsh fluorescent overhead competing with cold blue emergency strobes").
4. If the protagonist appears, include: [protagonist name], exhausted [age]-year-old [ethnicity] [build], [clothing], [physical condition reflecting Day N].
5. Threat is ALWAYS implied, never stated directly. No genre labels, no gore.
6. End with this exact style anchor (copy verbatim):
   {IMAGE_STYLE_ANCHOR}
7. Output ONE paragraph of vivid prose. No labels, no JSON, no markdown. 80–160 words.
"""
    result = mgr.call_llm(model_id, "Cinematographer", prompt)
    if result:
        result = strip_meta_commentary(result).strip()
        # Ensure style anchor is present
        if "cinematic photorealistic" not in result:
            result = result.rstrip(".") + f", {IMAGE_STYLE_ANCHOR}"
        return result
    # Fallback — never leave a blank prompt
    return (
        f"A desolate {scene_name.lower()} environment, no human presence visible, "
        f"emergency lighting casting harsh cold shadows, atmospheric tension, world-scale decay in background, "
        f"{IMAGE_STYLE_ANCHOR}"
    )


def generate_zone1_image_prompts(mgr, cold_open_text, model_id):
    """
    Generate 5 Zone 1 images for the cold open.
    Each image has a specific purpose per the image_generation.md spec.
    """
    zone1_purposes = [
        ("wide shot",   "THE HOOK — exact cold open location, crowd/environment frozen mid-action, threat implied not stated. Never mundane."),
        ("mid shot",    "Same location — first environmental sign something is wrong. Subtle detail that doesn't add up."),
        ("wide shot",   "World or crowd reaction at scale — protagonist small or absent, collective dread."),
        ("close-up",    "Protagonist reaction — face or body in sharp focus, fear without naming the threat."),
        ("POV shot",    "Threat implied at the edges of frame — viewer's perspective, never fully revealed."),
    ]

    prompts = []
    for idx, (shot_type, purpose) in enumerate(zone1_purposes, start=1):
        prompt = f"""
You are a cinematographer writing a Flux Schnell image generation prompt for a survival horror YouTube thumbnail / cold open frame.

Zone 1 Image {idx} of 5. Purpose: {purpose}
Required shot type: {shot_type}
Lighting: cold blue or harsh artificial light — never warm tones.

Cold open text (full):
{cold_open_text}

RULES:
1. Three mandatory layers — FOREGROUND / MID-GROUND / BACKGROUND — name each specifically.
2. Shot type must be {shot_type}.
3. Name competing light sources explicitly.
4. Threat is ALWAYS implied, never stated directly.
5. End with this exact style anchor (copy verbatim):
   {IMAGE_STYLE_ANCHOR}
6. Output ONE paragraph of vivid prose. No labels, no JSON, no markdown. 80–160 words.
"""
        result = mgr.call_llm(model_id, "Cinematographer", prompt)
        if result:
            result = strip_meta_commentary(result).strip()
            if "cinematic photorealistic" not in result:
                result = result.rstrip(".") + f", {IMAGE_STYLE_ANCHOR}"
        else:
            result = (
                f"Zone 1 cold open frame {idx}: {purpose}. "
                f"Harsh artificial light, threat implied, frozen environment, {IMAGE_STYLE_ANCHOR}"
            )
        prompts.append(result)
    return prompts

# ==========================================
# 6. THE EPIC PIPELINE
# ==========================================
def run_generator(mgr, outline_id, gen_id, enh_id, image_id, seo_id):
    """
    Full episode generation pipeline.
    All model IDs passed explicitly from interactive startup selection.
    Target: 25 scenes, 10,500–12,000 words, ~80 minutes runtime.
    Memory map updates always use GPT-4o mini (cheap logic engine).
    """
    MODEL_MEMORY = "openai/gpt-4o-mini"  # Fixed — logic/JSON only, no creative work

    # ── COLD OPEN (Scene 00) ─────────────────────────────────────────────────
    # ⚠ CRITICAL: Voice = ELEVENLABS (not am_michael). Character = NARRATOR.
    # Single chunk, 800–900 chars, clean prose — no Kokoro pacing tags.
    if not mgr.state.get("cold_open_done"):
        cold_open_text = generate_cold_open(mgr, gen_id)
        if cold_open_text:
            mgr.state["full_script_text"] += cold_open_text
            chunk_index = len(mgr.state["scene_chunks"]) + 1
            mgr.state["scene_chunks"].append({
                "Chunk#":      chunk_index,
                "Scene":       "00",
                "Scene_Name":  "Cold Open",
                "Character":   COLD_OPEN_CHARACTER,   # "NARRATOR"
                "Voice":       COLD_OPEN_VOICE,        # "ELEVENLABS" — ⚠ not am_michael
                "Speed":       COLD_OPEN_SPEED,        # 1.0 (ElevenLabs ignores this but schema requires it)
                "Status":      "TODO",                 # ⚠ must be TODO not PENDING
                "Text":        cold_open_text,
                "Audio_File":  None
            })

            # 5 Zone 1 image prompts for the cold open
            print("   >>> Generating Zone 1 image prompts (5 images)...")
            z1_prompts = generate_zone1_image_prompts(mgr, cold_open_text, image_id)
            asset_start = len(mgr.state["image_prompts"]) + 1
            for k, ip in enumerate(z1_prompts):
                mgr.state["image_prompts"].append({
                    "Image#":   asset_start + k,
                    "Label":    f"Zone1_ColdOpen_Image{k+1}",
                    "Status":   "TODO",
                    "Prompt":   ip,
                    "Filepath": None,
                    "Zone":     "Zone 1"   # ⚠ Zone 1 (not Zone 0)
                })

            mgr.state["cold_open_done"] = True
            mgr.save_checkpoint()
            print(f"   Cold open: {len(cold_open_text)} chars ✓  |  Zone 1: 5 images ✓")
        else:
            print("⚠️ Cold open generation failed, skipping.")

    # ── OUTLINE — 25 SCENES ──────────────────────────────────────────────────
    if not mgr.state.get("outline"):
        print(f"\n>>> Architecting 25-Scene {mgr.genre} arc...")
        outline_prompt = f"""
Create a 25-scene survival horror episode outline.
Genre: {mgr.genre}
Theme: {mgr.state['theme']}
Target: 10,500–12,000 words total across all 25 scenes (~80 minutes audio).
Each scene must average 420–480 words.

NARRATIVE ARC (mandatory):
{json.dumps(mgr.state['story_rules'])}

SCENE DESIGN RULES:
- Every scene must end on a change: discovery, cost, revelation, or irreversible decision.
- Introduce at least 2 named side characters across the 25 scenes (with gender noted).
- Scenes 3, 6, 9, 12, 15, 18, 21 must include a permanent loss or worsening condition.
- Every 3 scenes: open a new curiosity gap before the previous one resolves.

Return ONLY valid JSON — no markdown fences:
{{
  "protagonist": {{"name": "...", "age": 30, "build": "lean", "ethnicity": "...", "clothing": "...", "job": "..."}},
  "side_characters": [
    {{"name": "...", "gender": "male|female", "age_group": "young|mid|old", "role": "..."}}
  ],
  "scenes": [
    {{
      "scene_number": "01",
      "scene_name": "...",
      "location": "...",
      "objective": "...",
      "day_marker": "Day 1",
      "side_character_appears": null
    }}
  ]
}}

scene_number: zero-padded "01" through "25".
side_character_appears: character name string or null.
"""
        outline_raw = mgr.call_llm(outline_id, "Master Storyteller", outline_prompt, is_json=True)
        mgr.state["outline"] = outline_raw
        # Persist protagonist info for image prompts
        if outline_raw and "protagonist" in outline_raw:
            mgr.state["protagonist"] = outline_raw["protagonist"]
        if outline_raw and "side_characters" in outline_raw:
            mgr.state["side_characters"] = outline_raw["side_characters"]
            # Pre-assign Edge TTS voices to all side characters
            for sc in outline_raw["side_characters"]:
                assign_side_voice(sc["name"], sc.get("gender","male"), sc.get("age_group","mid"))
        mgr.save_checkpoint()

    scenes = mgr.state["outline"]["scenes"]
    side_chars_map = {sc["name"]: sc for sc in mgr.state.get("side_characters", [])}
    protagonist = mgr.state.get("protagonist", {})

    # Track shot type cycling (Zone 2 only) — no two consecutive same framing
    shot_index = 0

    # ── SCENE LOOP — 25 SCENES ───────────────────────────────────────────────
    for i, scene in enumerate(scenes):
        if i < mgr.state["completed_scenes"]:
            continue

        sc_name   = scene.get("side_character_appears")
        sc_info   = side_chars_map.get(sc_name) if sc_name else None
        loss_note = "CRITICAL: A permanent loss or irreversible worsening must occur in this scene." if scene['scene_number'] in {"03","06","09","12","15","18","21"} else ""
        day_marker = scene.get("day_marker", f"Day {i+1}")

        print(f"\n>>> Scene {scene['scene_number']}/25: {scene['scene_name']} ({day_marker})...")

        # Side character context block for prompt injection
        sc_context = ""
        if sc_info:
            sc_context = f"""
SIDE CHARACTER APPEARANCE — {sc_name}:
This scene includes dialogue from {sc_name} ({sc_info.get('role','')}).
Write 2–3 lines of their dialogue. Format as:
  [{sc_name.upper()}]: <dialogue line>
Keep dialogue brief, character-specific, no exposition dumps.
"""

        gen_prompt = f"""
Write Scene {scene['scene_number']} of a {mgr.genre} survival horror audio story.

SCENE OBJECTIVE: {scene['objective']}
LOCATION: {scene.get('location', 'Unknown')}
DAY MARKER: {day_marker}
WORLD STATE: {json.dumps(mgr.state['memory_map'])}
{loss_note}
{sc_context}

STRUCTURE (MANDATORY — enforce word counts):
- Opening (80–100 words): Hook with immediate tension. No scene headers.
- Middle (280–320 words): Sensory immersion, internal struggle, tactical trade-off weighed out loud.
- Ending (80–100 words): A new problem, cost, or worsening. NO resolution.

RULES:
- Target: 440–480 words minimum. Never under 400.
- Day marker ({day_marker}) must appear naturally in the narration.
- At least 1 specific number (counts, distances, temperatures) per scene.
- At least 1 sensory detail (smell, temperature, texture, sound) per scene.
- Protagonist never just decides — trade-offs weighed out loud.
- Self-aware dark humour allowed once per scene — not forced.
- Zero AI clichés: no 'heart pounded', 'held my breath', 'blood ran cold'.
- First-person POV. No scene headers, no word counts in output.
- PROHIBITIONS: no cinematic heroism, no speeches, no clean resolutions.
- Output scene prose ONLY.
"""
        scene_text = mgr.call_llm(gen_id, "Ruthless Cinematic Novelist", gen_prompt)
        
        # --- FALLBACK LOGIC ---
        if not scene_text:
            print(f"   ❌ Primary model failed. Triggering Fallback: Qwen 2.5 72B...")
            scene_text = mgr.call_llm(MODELS["3"]["id"], "Ruthless Cinematic Novelist", gen_prompt)
            
        if not scene_text:
            print(f"   🚨 CRITICAL FAILURE: Both primary and fallback failed for Scene {scene['scene_number']}. Saving progress and stopping.")
            return # Stop loop and exit to prevent sequence breaks
        # ---------------------

        scene_text = strip_meta_commentary(scene_text)

        # Word count floor — retry once if under 400
        wc = len(scene_text.split())
        if wc < 400:
            print(f"   ⚠️ Scene too short ({wc} words < 400). Retrying...")
            retry = mgr.call_llm(gen_id, "Ruthless Cinematic Novelist", gen_prompt)
            if retry:
                retry = strip_meta_commentary(retry)
                scene_text = retry if len(retry.split()) > len(scene_text.split()) else scene_text

        # Enhancement + humanisation (Qwen)
        print(f"   >>> Enhancing & humanising with Qwen...")
        enhance_prompt = f"""
Rewrite the scene below. Target: 440–480 words. Never go below 400 words.

ENHANCEMENT RULES:
- Slow pacing with physical discomfort (cold, hunger, muscle fatigue, pain).
- Increase environmental tension through sound — dripping, distant movement, wind.
- Remove all AI clichés: 'heart pounded', 'held my breath', 'blood ran cold', 'adrenaline', 'spine tingled'.
- Day marker ({day_marker}) must appear naturally — do not remove it.
- Preserve any side character dialogue exactly — do not rewrite it.
- Output scene prose ONLY. No headers, no labels, no word counts.

SCENE:
{scene_text}
"""
        enhanced = mgr.call_llm(enh_id, "Senior Editor & Humaniser", enhance_prompt)
        if enhanced:
            enhanced = strip_meta_commentary(enhanced)
            if len(enhanced.split()) >= 400:
                scene_text = enhanced
            else:
                print(f"   ⚠️ Enhanced too short ({len(enhanced.split())} words), keeping original.")

        mgr.state["full_script_text"] += f"\n\n{scene_text}"

        # ── Build Script sheet rows ──────────────────────────────────────────
        # Detect side character dialogue blocks and split into separate rows
        chunks_with_voices = []
        # Split on side character dialogue markers: [NAME]: ...
        dialogue_pattern = re.compile(r'\[([A-Z][A-Z\s]+)\]:\s*(.*?)(?=\[[A-Z]|\Z)', re.DOTALL)
        last_end = 0
        narrator_buffer = ""
        raw = scene_text

        # Walk through the scene and interleave narrator chunks + character chunks
        for match in dialogue_pattern.finditer(raw):
            # Narrator text before this dialogue block
            narrator_text = raw[last_end:match.start()].strip()
            if narrator_text:
                narrator_buffer += " " + narrator_text
                # Flush narrator chunks
                for ch in chunk_text(narrator_buffer.strip()):
                    chunks_with_voices.append({
                        "Character": DEFAULT_CHARACTER,
                        "Voice":     DEFAULT_VOICE,
                        "Speed":     DEFAULT_SPEED,
                        "Text":      ch
                    })
                narrator_buffer = ""

            # Side character dialogue
            char_name = match.group(1).strip().title()
            dialogue   = match.group(2).strip()
            sc_voice   = assign_side_voice(
                char_name,
                gender_hint=side_chars_map.get(char_name, {}).get("gender", "male"),
                age_hint=side_chars_map.get(char_name, {}).get("age_group", "mid")
            )
            # Dialogue is brief — single chunk, no further splitting
            chunks_with_voices.append({
                "Character": char_name,
                "Voice":     sc_voice,
                "Speed":     1.0,   # Edge TTS ignores speed; kept for schema
                "Text":      dialogue
            })
            last_end = match.end()

        # Remaining narrator text after last dialogue block
        remaining = raw[last_end:].strip()
        if remaining:
            narrator_buffer += " " + remaining
        if narrator_buffer.strip():
            for ch in chunk_text(narrator_buffer.strip()):
                chunks_with_voices.append({
                    "Character": DEFAULT_CHARACTER,
                    "Voice":     DEFAULT_VOICE,
                    "Speed":     DEFAULT_SPEED,
                    "Text":      ch
                })

        # If no dialogue was found, just chunk the whole scene as narrator
        if not chunks_with_voices:
            for ch in chunk_text(scene_text):
                chunks_with_voices.append({
                    "Character": DEFAULT_CHARACTER,
                    "Voice":     DEFAULT_VOICE,
                    "Speed":     DEFAULT_SPEED,
                    "Text":      ch
                })

        chunk_start_index = len(mgr.state["scene_chunks"]) + 1
        for j, row in enumerate(chunks_with_voices):
            mgr.state["scene_chunks"].append({
                "Chunk#":      chunk_start_index + j,
                "Scene":       scene['scene_number'],
                "Scene_Name":  scene['scene_name'],
                "Character":   row["Character"],
                "Voice":       row["Voice"],
                "Speed":       row["Speed"],
                "Status":      "TODO",   # ⚠ must be TODO not PENDING
                "Text":        row["Text"],
                "Audio_File":  None
            })

        # ── Zone 2 image prompt (1 per scene) ───────────────────────────────
        shot_type = SHOT_CYCLE[shot_index % len(SHOT_CYCLE)]
        shot_index += 1
        print(f"   >>> Generating Zone 2 image prompt ({shot_type})...")
        img_prompt = generate_image_prompt(
            mgr, scene_text, scene['scene_number'], scene['scene_name'],
            "Zone 2", len(mgr.state["image_prompts"]) + 1, shot_type, image_id
        )
        img_num = len(mgr.state["image_prompts"]) + 1
        mgr.state["image_prompts"].append({
            "Image#":   img_num,
            "Label":    f"Zone2_Scene{scene['scene_number']}",
            "Status":   "TODO",   # ⚠ must be TODO not PENDING
            "Prompt":   img_prompt,
            "Filepath": None,
            "Zone":     "Zone 2"
        })

        # ── Memory map update ────────────────────────────────────────────────
        mem_prompt = (
            f"Update this JSON survival state based on these scene events. "
            f"Return ONLY valid JSON with the same keys.\n\n"
            f"Scene events:\n{scene_text[:800]}\n\n"
            f"Current state:\n{json.dumps(mgr.state['memory_map'])}"
        )
        updated_mem = mgr.call_llm(MODEL_MEMORY, "Logic Engine", mem_prompt, is_json=True)
        if isinstance(updated_mem, dict):
            mgr.state["memory_map"] = updated_mem

        mgr.state["completed_scenes"] += 1
        mgr.save_checkpoint()

    # ── WORD COUNT CHECK ─────────────────────────────────────────────────────
    total_words = len(mgr.state["full_script_text"].split())
    print(f"\n📊 Total script: {total_words:,} words (target: 10,500–12,000)")
    if total_words < 10_500:
        print(f"   ⚠️ Under target by {10_500 - total_words:,} words. Consider re-running short scenes.")

    # ── SEO GENERATION ───────────────────────────────────────────────────────
    print("\n>>> Generating SEO package (Gemini Flash Lite)...")

    genre_label = mgr.genre  # e.g. "ZOMBIE OUTBREAK"

    seo_prompt = f"""
Generate a YouTube SEO package for a {genre_label} survival horror audio story.
Story summary (first 2,500 chars): {mgr.state["full_script_text"][:2500]}

SEO TITLE FORMULA — follow exactly, no exceptions:
  Primary:  "{genre_label}: I [first-person action verb] in [specific location] while [world-scale consequence]"
  Variant:  "{genre_label}: I [first-person action verb] in [specific location] Because [danger reason]"

TITLE RULES:
- Genre label in ALL CAPS at the start (use exactly: {genre_label})
- First-person "I" immediately after the colon
- Specific action, specific location — never generic
- Under 70 characters total
- NO "Episode N" anywhere in the title — kills CTR
- Generate 3 title options. Recommend one with a one-sentence reason.

DESCRIPTION FORMAT:
[One hook sentence — immediate stakes, no spoilers.]

[2–3 sentence summary — who, where, what threat, what's at risk. No ending spoilers.]

What's inside:
– [Beat 1 — tease situation, not outcome]
– [Beat 2]
– [Beat 3]
– [Beat 4]
– [Beat 5 — tease final dilemma only, never the resolution]

If you're new, subscribe for more long-form survival horror stories.
Comment your country — join the roll call and boost the signal.
Like the video if you want Part 2.

Keywords: [flat comma-separated list, 15–20 terms covering: core genre, story method, day tracking, content format, survival themes, atmosphere]

#[hashtag1] #[hashtag2] ... (6–8 tags: 2 broad genre + 2 threat-specific + 2 story-specific + #thelastsignal)

HASHTAG RULES:
- Always include #thelastsignal
- Always include one of: #zombieoutbreak / #nuclearwar / #survivalhorror
- 6–8 tags maximum

Return STRICT JSON (no markdown fences):
{{
  "episode": "EPXX — Auto-Generated",
  "title_1": "",
  "title_1_notes": "",
  "title_2": "",
  "title_2_notes": "",
  "title_3": "",
  "title_3_notes": "",
  "recommended_title": "",
  "recommended_title_reason": "",
  "description": "",
  "keywords": "",
  "hashtags": ""
}}
"""
    seo_data = mgr.call_llm(seo_id, "SEO Lead", seo_prompt, is_json=True)
    if not seo_data:
        seo_data = {
            "episode": "EPXX — Auto-Generated",
            "title_1": "", "title_1_notes": "",
            "title_2": "", "title_2_notes": "",
            "title_3": "", "title_3_notes": "",
            "recommended_title": "", "recommended_title_reason": "",
            "description": "", "keywords": "", "hashtags": ""
        }

    # ── THUMBNAIL GENERATION ─────────────────────────────────────────────────
    print(">>> Generating thumbnail prompt (Gemini Flash Lite)...")
    thumb_prompt = f"""
Generate a YouTube thumbnail design for a {genre_label} survival horror audio story.

THUMBNAIL LAYOUT: Two equal horizontal halves — top and bottom only. No vertical splits.
- TOP HALF: threat scene — cold, dangerous, blue-grey lighting, cinematic photorealistic.
- BOTTOM HALF: dark cramped survival shelter — lone survivor silhouette from behind,
  rough walls, scattered food cans, water bottles, knife, handgun, single dim flickering
  lantern, gritty mood, no warmth or comfort.
Text overlays the left side of the image spanning both halves.

GENRE LABEL OPTIONS: ZOMBIE OUTBREAK / NUCLEAR WAR / ALIEN INVASION (pick the most accurate).
STORY TITLE: must be action-driven, specific — never generic. Derived from the recommended SEO title.

Story context (first 1,500 chars): {mgr.state["full_script_text"][:1500]}
Recommended title: {seo_data.get("recommended_title", "")}

Return STRICT JSON (no markdown fences):
{{
  "chatgpt_prompt": "A YouTube thumbnail split strictly into two equal horizontal halves (top and bottom only, no vertical divisions). TOP HALF: [specific threat scene — location, threat at scale, cold blue-grey lighting, cinematic photorealistic, high contrast, tense atmosphere]. BOTTOM HALF: [dark cramped emergency makeshift shelter — rough walls, lone survivor silhouette seen from behind, scattered food cans, water bottles, knife, handgun, single dim flickering lantern casting harsh shadows, gritty survival mood, no warmth or comfort, cinematic photorealistic, high contrast]. Overlay text on the left side: \\"[GENRE LABEL]\\" in large bold red distressed font at top left, \\"[STORY TITLE LINE 1]\\" in bold white font below it. No vertical split, no side panels, 16:9, no watermarks.",
  "text_line_1_genre": "{genre_label}",
  "text_line_2_story": "",
  "text_line_3_story_cont": ""
}}
"""
    thumb_data = mgr.call_llm(seo_id, "Thumbnail Art Director", thumb_prompt, is_json=True)
    if not thumb_data:
        thumb_data = {
            "chatgpt_prompt": "", "text_line_1_genre": genre_label,
            "text_line_2_story": "", "text_line_3_story_cont": ""
        }

    # ── WRITE EXCEL — 6 SHEETS ───────────────────────────────────────────────
    filename = f"LastSignal_{mgr.genre.replace(' ','_')}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    print(f"\n>>> Writing Excel: {filename}")

    with pd.ExcelWriter(filename, engine='xlsxwriter') as writer:

        # Sheet 1: SEO
        seo_rows = [
            ("Field", "Value"),
            ("Episode",                   seo_data.get("episode", "EPXX")),
            ("Recommended Title",          seo_data.get("recommended_title", "")),
            ("Recommended Title Reason",   seo_data.get("recommended_title_reason", "")),
            ("Title 1 — RECOMMENDED",      seo_data.get("title_1", "")),
            ("Title 1 Notes",              seo_data.get("title_1_notes", "")),
            ("Title 2",                    seo_data.get("title_2", "")),
            ("Title 2 Notes",              seo_data.get("title_2_notes", "")),
            ("Title 3",                    seo_data.get("title_3", "")),
            ("Title 3 Notes",              seo_data.get("title_3_notes", "")),
            ("Description",                seo_data.get("description", "")),
            ("Keywords",                   seo_data.get("keywords", "")),
            ("Hashtags",                   seo_data.get("hashtags", "")),
        ]
        pd.DataFrame(seo_rows, columns=["Field", "Value"]).to_excel(
            writer, sheet_name="SEO", index=False, header=False
        )

        # Sheet 2: Thumbnail
        thumb_rows = [
            ("Field", "Value"),
            ("ChatGPT Prompt",            thumb_data.get("chatgpt_prompt", "")),
            ("Text Line 1 — Genre",        thumb_data.get("text_line_1_genre", "")),
            ("Text Line 2 — Story",        thumb_data.get("text_line_2_story", "")),
            ("Text Line 3 — Story cont.",  thumb_data.get("text_line_3_story_cont", "")),
        ]
        pd.DataFrame(thumb_rows, columns=["Field", "Value"]).to_excel(
            writer, sheet_name="Thumbnail", index=False, header=False
        )

        # Sheet 3: Script — Chunk# | Scene | Scene_Name | Character | Voice | Speed | Status | Text | Audio_File
        script_df = pd.DataFrame(mgr.state["scene_chunks"], columns=[
            "Chunk#", "Scene", "Scene_Name", "Character", "Voice", "Speed", "Status", "Text", "Audio_File"
        ])
        script_df.to_excel(writer, sheet_name="Script", index=False)

        # Sheet 4: Image Prompts — Image# | Label | Status | Prompt | Filepath | Zone
        img_df = pd.DataFrame(mgr.state["image_prompts"], columns=[
            "Image#", "Label", "Status", "Prompt", "Filepath", "Zone"
        ])
        img_df.to_excel(writer, sheet_name="Image Prompts", index=False)

        # Sheet 5: Audio Settings — full per-scene speed table
        audio_rows = [{"Scene": "00", "Speed": 1.0, "Voice": "ELEVENLABS", "Notes": "ElevenLabs Turbo 2.5 — Adam voice — clean prose cold open"}]
        scene_speeds = {
            "01": 0.96, "02": 0.96, "03": 0.96, "04": 1.00, "05": 0.96,
            "06": 0.90, "07": 0.96, "08": 0.96, "09": 0.96, "10": 1.00,
            "11": 0.96, "12": 0.90, "13": 0.96, "14": 0.96, "15": 0.90,
            "16": 0.96, "17": 1.00, "18": 0.90, "19": 0.96, "20": 0.96,
            "21": 0.90, "22": 0.96, "23": 1.00, "24": 0.96, "25": 0.96,
        }
        for sc_num, spd in scene_speeds.items():
            tone = "action pace" if spd == 1.00 else ("emotional beat — quietest" if spd == 0.90 else "standard narration")
            audio_rows.append({"Scene": sc_num, "Speed": spd, "Voice": DEFAULT_VOICE, "Notes": f"Kokoro am_michael — {tone}"})
        # Side character rows
        for char_name, voice in ASSIGNED_SIDE_VOICES.items():
            audio_rows.append({"Scene": "—", "Speed": 1.0, "Voice": voice, "Notes": f"Edge TTS — {char_name.title()}"})
        pd.DataFrame(audio_rows, columns=["Scene", "Speed", "Voice", "Notes"]).to_excel(
            writer, sheet_name="Audio Settings", index=False
        )

        # Sheet 6: Assembly Settings
        assembly_rows = [
            {"Scene": "00", "Offset_Sec": 0,    "SFX_File": "ambient_hum.wav",      "Volume_dB": -18, "Loop": "YES", "Note": "Base ambient layer — cold open"},
            {"Scene": "01", "Offset_Sec": 0,    "SFX_File": "distant_sirens.wav",   "Volume_dB": -20, "Loop": "NO",  "Note": "Scene transition sting"},
            {"Scene": "ALL","Offset_Sec": "—",  "SFX_File": "scene_sting.wav",       "Volume_dB": -15, "Loop": "NO",  "Note": "Scene transitions — fade in 0.5s / fade out 1.0s"},
        ]
        pd.DataFrame(assembly_rows, columns=["Scene","Offset_Sec","SFX_File","Volume_dB","Loop","Note"]).to_excel(
            writer, sheet_name="Assembly Settings", index=False
        )

    print(f"\n✅ COMPLETE: {filename}")
    print(f"   Script chunks : {len(mgr.state['scene_chunks'])} (Cold open: 1 ELEVENLABS + {len(mgr.state['scene_chunks'])-1} Kokoro/Edge TTS)")
    print(f"   Image prompts : {len(mgr.state['image_prompts'])} (Zone 1: 5 | Zone 2: {len(mgr.state['image_prompts'])-5})")
    print(f"   Total words   : {total_words:,}")
    print(f"   Side voices   : {dict(ASSIGNED_SIDE_VOICES)}")
    print(f"💰 Total API cost: ${mgr.total_cost:.4f}")


# ==========================================
# 7. GENRE MENU & RUNTIME
# ==========================================
def get_genre_choice():
    genres = {
        "1": "ZOMBIE OUTBREAK",
        "2": "NUCLEAR WAR",
        "3": "NATURE APOCALYPSE",
        "4": "ALIEN INVASION",
        "5": "OTHER SURVIVAL"
    }
    print("\n--- SELECT GENRE ---")
    for k, v in genres.items():
        print(f"[{k}] {v}")
    choice = input("\nChoice [1-5]: ")
    if choice == "5":
        return input("Enter Custom Genre (e.g., ELDRITCH HORROR): ").upper()
    return genres.get(choice, "ZOMBIE OUTBREAK")


def get_model_choice(step_name, default_key):
    """Interactive model selector. Shows full menu, returns model ID string."""
    print(f"\n--- SELECT MODEL FOR: {step_name.upper()} ---")
    for k, v in MODELS.items():
        marker = " [DEFAULT]" if k == default_key else ""
        print(f"[{k}] {v['name']}{marker}  (in=${v['in']}/M  out=${v['out']}/M)")
    choice = input(f"Choice [1-{len(MODELS)}] (Enter = default): ").strip()
    selected = MODELS.get(choice, MODELS[default_key])
    print(f"    ✔ {selected['name']}")
    return selected["id"]


if __name__ == "__main__":
    print("=" * 60)
    print("  THE LAST SIGNAL — EPIC EPISODE GENERATOR")
    print("  25 scenes | 10,500–12,000 words | ~80 min runtime")
    print("=" * 60)

    selected_genre = get_genre_choice()
    mgr = PipelineManager(genre=selected_genre)
    mgr.load_checkpoint()

    if not mgr.state["theme"]:
        mgr.state["theme"] = input(f"\nEnter {selected_genre} episode theme/concept:\n> ").strip() or "Survival in a dead world."

    # Interactive model selection — press Enter to accept the shown default
    outline_model = get_model_choice("Outline (story architecture)",    MODEL_DEFAULT_OUTLINE)
    gen_model     = get_model_choice("Script Gen (scene prose)",        MODEL_DEFAULT_SCRIPT)
    enh_model     = get_model_choice("Enhancement / Humanise",          MODEL_DEFAULT_ENHANCE)
    image_model   = get_model_choice("Image Prompts (vivid cinematic)", MODEL_DEFAULT_IMAGE)
    seo_model     = get_model_choice("SEO & Thumbnail (structured JSON)",MODEL_DEFAULT_SEO)

    print("\n" + "=" * 60)
    print("  CONFIRMED MODEL ROUTING")
    print(f"  Outline  : {outline_model.split('/')[-1]}")
    print(f"  Script   : {gen_model.split('/')[-1]}")
    print(f"  Enhance  : {enh_model.split('/')[-1]}")
    print(f"  Image    : {image_model.split('/')[-1]}")
    print(f"  SEO      : {seo_model.split('/')[-1]}")
    print(f"  Memory   : gpt-4o-mini (fixed)")
    print("=" * 60)
    input("\nPress Enter to start generation...")

    run_generator(mgr, outline_model, gen_model, enh_model, image_model, seo_model)