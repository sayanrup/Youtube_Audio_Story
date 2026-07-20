import os
import json
import re
import random
import requests
import pandas as pd
from datetime import datetime
import time

# ==========================================
# 1. CONFIGURATION & EXPERT MODELS
# ==========================================
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")

MODELS = {
    "1": {"name": "Gemini 2.5 Flash (SEO/JSON)",                       "id": "google/gemini-2.5-flash",      "in": 0.30, "out": 2.50},
    "2": {"name": "GLM-4.6 (Emotional Enhancer & Humaniser)",         "id": "z-ai/glm-4.6",                 "in": 0.43, "out": 1.74},
    "3": {"name": "Qwen 2.5 72B (Outline, Image Prompts & Critic)",   "id": "qwen/qwen-2.5-72b-instruct",  "in": 0.36, "out": 0.40},
    "4": {"name": "GPT-4o mini (Logic & Controlled Rewrite)",         "id": "openai/gpt-4o-mini",           "in": 0.15, "out": 0.60},
    "5": {"name": "DeepSeek V3 (Best Long-Form Prose)",               "id": "deepseek/deepseek-chat",       "in": 0.2002, "out": 0.8001},
    "6": {"name": "Mistral Medium 3 (Prose & Prompt Writing)",        "id": "mistralai/mistral-medium-3",   "in": 0.40, "out": 2.00}
}

# Recommended defaults shown in the interactive menu (key = MODELS key above)
# To change: edit the number below to match the MODELS key you want (e.g. "2", "4").
MODEL_DEFAULT_OUTLINE = "3"   # Qwen 2.5 72B
MODEL_DEFAULT_SCRIPT  = "5"   # DeepSeek V3
MODEL_DEFAULT_ENHANCE = "2"   # GLM-4.6
MODEL_DEFAULT_IMAGE   = "3"   # Qwen 2.5 72B — vivid creative prose
MODEL_DEFAULT_SEO     = "1"   # Gemini 2.5 Flash — reliable JSON mode
# NOTE: Perplexity Sonar was tried here for its search-grounding, but its response_format
# json_object support is documented as inconsistent via OpenRouter — every SEO/thumbnail call
# failed with "Provider returned error" and silently fell back to blank placeholder data.
# Don't put a Perplexity model in this slot unless response_format enforcement is dropped too.

def model_name_for_id(model_id):
    """Look up a MODELS display name from its OpenRouter id — for accurate status prints."""
    return next((m["name"] for m in MODELS.values() if m["id"] == model_id), model_id)

CHECKPOINT_FILE = "last_signal_epic_checkpoint.json"

# Default TTS settings for main narration rows (Scenes 01–08 + end screen)
DEFAULT_CHARACTER = "NARRATOR"
DEFAULT_SPEED     = 0.96

# Narrator voice is randomized per episode, by gender first — user-curated
# shortlist after auditioning the full Kokoro voice pack (see test_kokoro_voices.py).
# bm_daniel/bm_lewis removed — user flagged both as too dark/heavy/gritty for a
# normal engaging narrator read.
MALE_NARRATION_VOICES = ["am_echo", "am_eric", "am_liam", "am_onyx", "am_puck"]
FEMALE_NARRATION_VOICES = ["af_heart", "af_jessica", "af_kore", "af_river", "af_sky"]

def get_next_narrator_voice():
    """Pick a random narrator voice for a new episode: gender first (50/50),
    then a random voice within that gender's shortlist."""
    gender = random.choice(["male", "female"])
    pool = MALE_NARRATION_VOICES if gender == "male" else FEMALE_NARRATION_VOICES
    return random.choice(pool)

# Side character Kokoro voice pool — gender-matched, one voice per named character.
# Key = character name (uppercase), Value = Kokoro voice ID.
# NOTE: this can overlap with the narrator shortlists above — assign_side_voice()
# below always excludes whatever voice was picked for THIS episode's narrator
# (seeded into ASSIGNED_SIDE_VOICES as "__NARRATOR__"), so a side character can
# never end up sounding identical to the narrator even when pools overlap.
SIDE_CHARACTER_VOICES = {
    # Males
    "DEFAULT_MALE_YOUNG":  "am_puck",
    "DEFAULT_MALE_MID":    "am_fenrir",
    "DEFAULT_MALE_OLD":    "am_onyx",
    # Females
    "DEFAULT_FEMALE_YOUNG":"af_sky",
    "DEFAULT_FEMALE_MID":  "af_nova",
    "DEFAULT_FEMALE_OLD":  "af_river",
}
# Populated at runtime: maps character name → assigned Kokoro voice.
# "__NARRATOR__" is a reserved sentinel key (not a real character) used only to
# reserve the episode's narrator voice out of the side-character pool.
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
            "narrator_voice": "",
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
        print(f"💾 Checkpoint: {self.state['completed_scenes']}/8 Scenes Saved.")

    def load_checkpoint(self):
        if os.path.exists(CHECKPOINT_FILE):
            try:
                with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
                    self.state = json.load(f)
                # Migrate old checkpoints that predate new keys
                self.state.setdefault("image_prompts", [])
                self.state.setdefault("scene_chunks", [])
                self.state.setdefault("narrator_voice", "")
                return True
            except json.JSONDecodeError:
                print(f"⚠️ Checkpoint file is corrupted. Starting fresh.")
                return False
        return False

    def call_llm(self, model_id, system_prompt, user_prompt, is_json=False, retries=2, max_tokens=4096):
        model_data = next((m for m in MODELS.values() if m["id"] == model_id), {"id": model_id, "in": 0.0, "out": 0.0})
        headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"}
        payload = {
            "model": model_data["id"],
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            "temperature": 0.55,
            "max_tokens": max_tokens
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
                # OpenRouter returns the authoritative billed cost in usage.cost on every response —
                # use it directly since it accounts for caching discounts/upstream provider pricing
                # that our static MODELS price table can't know about. Fall back to manual calc only
                # if a response is ever missing it.
                if isinstance(usage.get("cost"), (int, float)):
                    self.total_cost += usage["cost"]
                else:
                    self.total_cost += (usage["prompt_tokens"]/1e6 * model_data["in"]) + (usage["completion_tokens"]/1e6 * model_data["out"])

                content = res_data["choices"][0]["message"]["content"]

                if is_json:
                    try:
                        return json.loads(content)
                    except:
                        # Models sometimes wrap JSON in ```json fences despite instructions — strip and retry parse.
                        fenced = re.search(r"```(?:json)?\s*(.*?)\s*```", content, re.DOTALL)
                        if fenced:
                            try:
                                return json.loads(fenced.group(1))
                            except:
                                pass
                        print(f"⚠️ JSON parse failed (Attempt {attempt+1})")
                        if attempt < retries:
                            time.sleep(3)
                            continue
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
    """
    Remove LLM preamble/postamble lines like 'Scene 01 — expanded, 750 words',
    plus formatting leaks (markdown emphasis, isolated 'Day N' headers, stray
    quote/apostrophe characters) that occasionally slip through despite the
    "no markdown/no labels/no quotes/no apostrophes" prompt rules — this text
    goes straight into Kokoro with no other sanitization, so this is the only
    backstop before it reaches the TTS engine.
    """
    if not text:
        return text
    lines = text.strip().splitlines()
    clean = []
    skip_pattern = re.compile(
        r'^\s*(scene\s+\d+|expanded|enhanced|rewritten|word count|here\s+(is|are)|below\s+is'
        r'|---+|===+|\*\*\*+)',
        re.IGNORECASE
    )
    day_header_pattern = re.compile(r'^\s*\*{0,2}day\s+\d+\*{0,2}\s*$', re.IGNORECASE)
    for line in lines:
        if skip_pattern.match(line) or day_header_pattern.match(line):
            continue
        clean.append(line)
    result = "\n".join(clean).strip()
    # Strip markdown emphasis (**bold**, *italic*) that shouldn't be in spoken narration.
    result = re.sub(r'\*{1,3}(.+?)\*{1,3}', r'\1', result, flags=re.DOTALL)
    result = result.replace('*', '')  # catch any unpaired stragglers
    # Strip any quotation mark or apostrophe (straight or curly) that slipped through —
    # this is fed straight to Kokoro, so none of these should ever reach it.
    result = re.sub(r'[\'‘’"“”]', '', result)
    return result


def assign_side_voice(character_name, gender_hint="male", age_hint="mid"):
    """
    Assign a stable Kokoro voice to a named side character.
    Reuses the same voice if the character appears again in this session.
    gender_hint: 'male' | 'female'
    age_hint:    'young' | 'mid' | 'old'
    """
    key = character_name.upper()
    if key in ASSIGNED_SIDE_VOICES:
        return ASSIGNED_SIDE_VOICES[key]

    pool_key = f"DEFAULT_{gender_hint.upper()}_{age_hint.upper()}"
    voice = SIDE_CHARACTER_VOICES.get(pool_key, "am_fenrir")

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


# ==========================================
# 5. IMAGE PROMPT GENERATOR — VIVID CINEMATIC
# ==========================================
# Style anchor appended to every single image prompt — never omit
IMAGE_STYLE_ANCHOR = (
    "cinematic photorealistic, dramatic natural lighting, high detail, "
    "film grain, shallow depth of field, apocalyptic atmosphere, 16:9, no text, no watermarks"
)

# Shot type distribution enforced across the episode
# We cycle through this list so consecutive images never share the same framing.
# No "close-up" — a close-up on a face is exactly the human-centric framing we
# want to avoid; every entry here keeps the environment as the widest possible
# subject in frame.
SHOT_CYCLE = ["wide shot", "mid shot", "wide shot", "establishing shot", "mid shot", "wide shot", "POV shot", "mid shot"]

def generate_image_prompt(mgr, scene_text, scene_number, scene_name, zone, image_index, shot_type, model_id):
    """
    Generate ONE vivid cinematic image prompt per scene.
    The environment/scenery is the primary subject — any human figure stays
    small, distant, or silhouetted in the background. Two-layer composition:
    mid-ground / background. Style anchor always appended.
    """
    lighting_note = "competing light sources — cool hard light for danger, warm soft for memory/flashback"

    prompt = f"""
You are a cinematographer writing a Flux Schnell image generation prompt for a survival horror YouTube episode.

Scene: {scene_name} (Scene {scene_number})
Zone: {zone}
Required shot type: {shot_type}
Lighting requirement: {lighting_note}

Scene excerpt (first 600 chars for context):
{scene_text[:600]}

RULES — FOLLOW EXACTLY:
1. The ENVIRONMENT is the primary subject of every image — the scene's location, scale, and
   atmosphere must dominate the frame. This is a scenery shot, not a portrait.
2. Three mandatory layers:
   - MID-GROUND: immediate environment and action — name it specifically.
   - BACKGROUND: world scale, atmosphere, threat implied at the edges — name it specifically.
3. Shot type must be {shot_type} — enforce this strictly in the composition.
4. Name competing light sources explicitly (e.g. "harsh fluorescent overhead competing with cold blue emergency strobes").
5. HUMANS — STRICT RULE: if the protagonist or any character appears, they must be small,
   distant, partially obscured, silhouetted, or seen from behind/the side — NEVER a foreground
   close-up on a face. Do NOT describe facial expressions, eyes, or up-close physical features.
   One brief identifying detail (silhouette, posture, clothing) is enough — the person is part
   of the scene, not the subject of it.
6. Threat is ALWAYS implied, never stated directly. No genre labels, no gore.
7. End with this exact style anchor (copy verbatim):
   {IMAGE_STYLE_ANCHOR}
8. Output ONE paragraph of vivid prose. No labels, no JSON, no markdown. 80–160 words.
"""
    result = mgr.call_llm(model_id, "Cinematographer", prompt, max_tokens=400)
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


# ==========================================
# 6. THE EPIC PIPELINE
# ==========================================
def run_generator(mgr, outline_id, gen_id, enh_id, image_id, seo_id):
    """
    Full episode generation pipeline.
    All model IDs passed explicitly from interactive startup selection.
    Target: 8 scenes, 6,000–7,200 words, ~40–48 minutes runtime.
    Memory map updates always use GPT-4o mini (cheap logic engine).
    """
    MODEL_MEMORY = "openai/gpt-4o-mini"  # Fixed — logic/JSON only, no creative work

    # ── OUTLINE — 8 SCENES ────────────────────────────────────────────────────
    if not mgr.state.get("outline"):
        print(f"\n>>> Architecting 8-Scene {mgr.genre} arc...")
        outline_prompt = f"""
Create a 8-scene survival horror episode outline.
Genre: {mgr.genre}

THEME (this is the user's exact premise — treat it as the spine of the whole outline):
"{mgr.state['theme']}"

PREMISE FIDELITY — MANDATORY:
- The outline must be built AROUND the specific premise above, not a generic day-by-day
  survival diary. If the theme describes a special mechanic or twist — e.g. reincarnation,
  a time loop, being sent/reborn back before the disaster starts, remembering a previous
  timeline, foreknowledge of what's coming — that mechanic must actively drive the plot:
  the protagonist should be shown acting on what they already know (prepping supplies early,
  avoiding a death they remember, warning someone who doesn't believe them), and scenes should
  explore where that foreknowledge helps, where it fails or isn't perfect, and what changes
  because they're acting differently "this time."
- Do not flatten a distinctive premise into a standard survival memoir. If in doubt, re-read
  the THEME line and make sure a reader could tell this exact outline apart from a generic
  one for the same genre.
- Target: 6,000–7,200 words total across all 8 scenes (~40–48 minutes audio).
Each scene must average 750–900 words.

NARRATIVE ARC (a shape to adapt, not a script to force verbatim — bend it to fit the THEME
and its mechanic above; the "core_drive"/"tone"/"stakes_rule" still apply, but the "arc" stages
should reflect the actual premise, e.g. a foreknowledge premise might arc through
confidence-in-knowledge → knowledge diverging from reality → adaptation → cost → reckoning):
{json.dumps(mgr.state['story_rules'])}

SCENE DESIGN RULES:
- Every scene must end on a change: discovery, cost, revelation, or irreversible decision.
- Introduce at least 2 named side characters across the scenes (with gender noted).
- Scenes 3, 5 must include a permanent loss or worsening condition.
- Every 2 scenes: open a new curiosity gap before the previous one resolves.
- Plan for real character development (relationships, decisions that reveal who the protagonist
  is, at least one meaningful plot twist or reversal) — this arc is as important as the survival
  stakes, not a backdrop to them.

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

scene_number: zero-padded "01" through "08".
side_character_appears: character name string or null.
"""
        outline_raw = None
        for outline_attempt in range(3):
            outline_raw = mgr.call_llm(outline_id, "Master Storyteller", outline_prompt, is_json=True, max_tokens=2000)
            if outline_raw and "scenes" in outline_raw:
                break
            print(f"⚠️ Outline generation attempt {outline_attempt+1}/3 failed, retrying...")
            outline_raw = None

        if not outline_raw:
            print("❌ Outline generation failed after 3 attempts. Aborting — no scenes to build from.")
            print("   Checkpoint has been saved with progress so far; re-run to retry the outline step.")
            mgr.save_checkpoint()
            return

        mgr.state["outline"] = outline_raw
        # Persist protagonist info for image prompts
        if "protagonist" in outline_raw:
            mgr.state["protagonist"] = outline_raw["protagonist"]
        if "side_characters" in outline_raw:
            mgr.state["side_characters"] = outline_raw["side_characters"]
            # Pre-assign Kokoro voices to all side characters
            for sc in outline_raw["side_characters"]:
                assign_side_voice(sc["name"], sc.get("gender","male"), sc.get("age_group","mid"))
        mgr.save_checkpoint()

    scenes = mgr.state["outline"]["scenes"]
    side_chars_map = {sc["name"]: sc for sc in mgr.state.get("side_characters", [])}
    protagonist = mgr.state.get("protagonist", {})

    # Track shot type cycling (Zone 2 only) — no two consecutive same framing
    shot_index = 0

    # ── SCENE LOOP — 8 SCENES ─────────────────────────────────────────────────
    for i, scene in enumerate(scenes):
        if i < mgr.state["completed_scenes"]:
            continue

        sc_name   = scene.get("side_character_appears")
        sc_info   = side_chars_map.get(sc_name) if sc_name else None
        loss_note = "CRITICAL: A permanent loss or irreversible worsening must occur in this scene." if scene['scene_number'] in {"03","05"} else ""
        day_marker = scene.get("day_marker", f"Day {i+1}")

        print(f"\n>>> Scene {scene['scene_number']}/8: {scene['scene_name']} ({day_marker})...")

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
Write a viral YouTube survival-horror narration script.

Genre: {mgr.genre}

SCENE OBJECTIVE:
{scene['objective']}

LOCATION:
{scene.get('location', 'Unknown')}

DAY MARKER:
{day_marker}

WORLD STATE (for your own continuity reference only — do NOT recite this back or restate an
established fact, like a current inventory count or health status, as a reminder line. Only
mention it if this scene actually changes it or the current action depends on it right now):
{json.dumps(mgr.state['memory_map'])}

{loss_note}
{sc_context}

POV — NON-NEGOTIABLE:
- Written entirely in FIRST PERSON, past tense — "I" throughout, as the protagonist recounting what happened to them.
- Never switch to second person ("you") or third person ("he/she/[name]") anywhere in this scene.
- This is my own survival account, not a narrator explaining someone else's story.

STYLE REFERENCE:
- Casual but intelligent YouTube storyteller
- Sounds like a real person recounting terrifying implications as I lived them
- Fast-moving curiosity-driven narration
- Similar pacing to first-person survival-story YouTube channels
- NEVER write like a novelist
- NEVER overwrite descriptions
- NEVER sound poetic or cinematic

PROSE RHYTHM — DEFAULT IS FLOWING, NOT CHOPPY:
- Default sentence rhythm is natural, comma-linked prose that carries two or more related
  actions/facts/details in one sentence — NOT a string of short subject-verb sentences
  ("I got up. I looked around. I froze."). That staccato stacking reads like a checklist,
  not like someone telling a story.
- Reserve short, single-clause, full-stop sentences for real emphasis only: a reveal, a sudden
  realization, a peak-emotion beat, or the instant right before something happens.
- When you DO drop into a short sentence for emphasis, keep any comma-joined sentence around it
  to at most two clauses — never stack three or four clauses into one sentence. If a passage
  feels choppy, fix it by varying the rhythm, not by fusing a pile of short sentences into one
  long multi-clause sentence — that reads even more mechanical, not less.
- Don't stack multiple two-clause sentences back to back either — that becomes its own
  mechanical pattern. Vary sentence length and shape from one sentence to the next.
- One moment per paragraph — don't cram multiple distinct beats into a single paragraph.
- Rhetorical questions can express confusion or dread occasionally, but don't stack them near
  each other — most of the time the flowing narration itself should carry the confusion
  without needing one.

CORE STYLE RULES:
- Use simple direct language
- Every paragraph must introduce:
  - a new implication
  - a new survival problem
  - a new horrifying realization
  - OR a new tradeoff

- Every 20–40 seconds introduce a curiosity gap — but VARY the wording every single time, and
  vary the DELIVERY too: sometimes it's its own short punchy line, but often it should be woven
  into the middle of a longer flowing sentence instead of always standing alone. Never stack
  more than one of these pivot lines back to back in the same short rhythm. Treat "nobody talks
  about this" as a last-resort option, not a default — do not lean on it. The lines below are
  flavor/inspiration only, not a script to copy verbatim:
  - “But here is the problem.”
  - “And this gets worse.”
  - “That sounds manageable until you realize…”
  - “But this creates another issue.”

CHARACTER & PLOT FOCUS — THIS MATTERS AS MUCH AS THE SURVIVAL STAKES:
- This scene has to do real work on character and plot, not just escalate danger. Show a
  decision, a relationship beat, a flaw, or a belief of mine that gets tested.
- If the outline calls for a twist, reveal, or reversal in this scene, land it clearly — don't
  bury it under atmosphere or a generic danger update.
- Side character dialogue (if present) should reveal something about them or push the plot
  forward, not just restate danger I already know about.

PRACTICAL SURVIVAL DETAIL — WHEN I'M STUCK, WAITING, OR SHORT ON A RESOURCE:
- Describe in plain, conversational terms what I actually did about it and what I used —
  ordinary found/household materials, explained the way a person would casually tell a friend,
  not a numbered how-to list and not lab-precise or overly technical.
  Example level of detail: "I found an empty bottle, stuffed some gauze in the neck, layered in
  gravel and a bit of charcoal from the fireplace, and let it drip through twice."
- A few sentences woven naturally into the narration is enough — don't turn it into a
  standalone instructional aside.

EMOTION — SHOW A SENSATION, DON'T NAME THE FEELING:
- Don't name an emotion outright ("I was scared," "I got angry"). Show it through a physical
  sensation or action instead, written inline as part of a flowing sentence — not carved out as
  its own isolated staccato beat.
  GOOD: "My hands would not stay still long enough to get the cap back on the bottle."
  BAD: "I was terrified."

MUNDANE TEXTURE — DON'T CUT THIS FOR EFFICIENCY:
- Include at least one small, non-plot-advancing detail per scene — a failed attempt, an
  irrelevant observation, food that's too salty, a door that sticks. These are what make it
  sound like a real memory instead of a tightly plotted script. Don't trim them out for pacing.

VERY IMPORTANT:
The horror must come from LOGIC and REALISM.
Not dramatic wording.

GOOD:
“I did not know gasoline expires in months. Which meant the convoy we were counting on would be useless before the year was out.”

BAD:
“The smell of gasoline and decay filled the air as the convoy crawled through darkness.”

STRUCTURE:
1. Open with what I noticed or realized in the moment
2. Expand the real-world implication as I understood it
3. Escalate into a worse secondary consequence I now face
4. End by introducing the next horrifying implication

Occasionally (not every scene — maybe 1 in 3) you may note how this is worse than movies or games make it look. Keep it generic ("most apocalypse movies never show this") — never name a specific film, show, or game title.

TONE:
- grounded
- analytical
- conversational
- occasionally sarcastic
- emotionally restrained
- intelligent but accessible

PACING:
- constant forward movement
- avoid lingering on scenes
- avoid detailed choreography
- avoid dialogue-heavy writing

SETTING & LANGUAGE (US audience):
- Imperial units only (miles, °F, lbs, gallons) — never metric.
- Currency in USD ($).
- American English spelling and idiom.

ABSOLUTE PROHIBITIONS:
- NO “heart pounding”
- NO “blood ran cold”
- NO “coppery smell”
- NO “eerie silence”
- NO overdescribing environments
- NO cinematic prose
- NO excessive body sensations
- NO melodrama
- NO movie-script writing
- NO roleplay narration
- NO fake AI tension writing
- NO profanity or strong language
- NO graphic gore or gratuitous violence description — keep it advertiser-friendly
- NO explicit foreshadowing lines ("I'd think about that moment a lot in the days that
  followed") — reads like a trailer voiceover and kills the subtlety
- NO counting your own reasons out loud ("for three reasons...")
- NO tidy "not X, but Y" aphorism lines, especially as a closer — sounds too clever/writerly
- NO overly symmetric parallel sentences ("I did this. They didn't do that.") — too neat to
  sound spontaneous
- NO three or more short sentences in a row sharing the same rhythm and length
- NO repeating the same rhetorical device (a rhetorical question, a parallel construction)
  twice close together — reads as "applying a technique," not as something organic
- NO excessive em-dashes — reads robotic. Ellipses are fine, but rare, only for a genuine pause

TARGET LENGTH:
750–900 words. This is a floor, not a ceiling — do not wrap up early. Keep developing
the scene's implications until you've reached at least 750 words.

OUTPUT — THIS IS A TEXT-TO-SPEECH SCRIPT, NOT A DOCUMENT:
- Output must be purely the story — nothing else. No scene headers, no screenplay formatting,
  no notes, no meta commentary, no labels of any kind.
- No double quotation marks (") anywhere in the text.
- No apostrophes (') anywhere in the text — this includes contractions. Spell every one out in
  full instead: "do not" not "don't", "I have" not "I've", "was not" not "wasn't", "it is" not
  "it's", "that is" not "that's". Avoid possessive constructions that need an apostrophe too —
  rephrase instead (say "his jacket" or "the jacket he was wearing," not "the man's jacket").
- No asterisks (*) — never wrap words in ** or * for emphasis.
- No "Day N" anywhere — not as an opening header, not as a standalone line, not as a bracketed
  tag, anywhere in the scene. If the day matters, weave it into a sentence the way someone would
  actually say it out loud ("By the third day, I had not eaten in..."), never as a marker set
  apart from the prose.
"""

        scene_text = mgr.call_llm(
            gen_id,
            "Viral YouTube survival horror storyteller",
            gen_prompt,
            max_tokens=1800
        )

        if not scene_text:
            print(f"   ❌ Scene {scene['scene_number']} generation failed.")
            continue

        scene_text = strip_meta_commentary(scene_text).strip()

        enhance_prompt = f"""
Rewrite this into a natural high-retention YouTube narration.

DAY MARKER:
{day_marker}

POV — NON-NEGOTIABLE:
- The original is written in FIRST PERSON ("I"). Keep it in first person, past tense, throughout.
- Never shift to second person ("you") or third person ("he/she/[name]").

STEP 1 — SCAN THE SCENE BELOW FOR THESE SPECIFIC PROBLEMS FIRST (silently — don't print the
scan, just use it to target your rewrite; only fix what's actually present, don't rewrite
something that isn't broken):
1. Repeated stock phrases — the same curiosity-gap line ("nobody talks about this", "but
   here's the problem", etc.) used more than once in this scene.
2. A fact restated as a reminder — e.g. mentioning "I only have one bullet" or a health/
   inventory detail more than once as if reminding the listener, instead of only when it's
   newly relevant to what's happening right now.
3. Generic survival-diary drift — passages that could belong to any standard apocalypse
   story and ignore this story's specific premise or twist.
4. Missing character/plot development — stretches of pure hazard-escalation with no
   decision, relationship beat, flaw, or twist/reveal.
5. Vague survival-tactic detail — a moment where I'm stuck or improvising that stays abstract
   ("I found a way to filter water") instead of naming the actual found materials and what I
   did with them, in plain conversational terms.
6. Generic AI-sounding prose — purple/cinematic wording, cliché horror phrasing, roleplay-style
   narration.
7. Choppy rhythm — three or more short, same-length, same-structure sentences stacked in a row
   ("I got up. I looked around. I froze."). Default rhythm should be flowing, comma-linked
   sentences carrying two or more related details together; short sentences are for real
   emphasis only (a reveal, a sudden realization, a peak-emotion beat) — and even then, cap any
   comma-joined sentence at two clauses, never three or four. Don't fix choppiness by fusing a
   pile of short sentences into one long multi-clause monster — that's more mechanical, not less.
8. Named emotion instead of shown sensation — "I was scared/terrified/furious" instead of a
   physical sensation or action that implies it, folded into a flowing sentence rather than
   isolated as its own beat.
9. Missing mundane texture — no small non-plot detail anywhere in the scene (a failed attempt,
   an irrelevant observation, something trivially annoying). Real recollection has some of these;
   a scene where every line serves the plot reads as over-engineered.
10. Writerly tells — an explicit foreshadowing line ("I'd think about that a lot later"), an
    out-loud rule-of-three count ("for three reasons..."), a tidy "not X, but Y" aphorism
    (especially as a closer), an overly symmetric parallel sentence, or the same rhetorical
    device (question, parallel construction) repeated twice close together. Any of these reads
    as "a technique being applied," not something organic.
11. Excessive em-dashes, or an ellipsis used somewhere that isn't a genuine pause.
12. Banned punctuation/labels — this script is fed directly into a text-to-speech engine, so
    any double quotation mark ("), apostrophe ('), or asterisk (*) anywhere in the text must be
    removed, and so must any literal "Day N" label appearing anywhere (header, standalone line,
    or bracketed tag).

STEP 2 — REWRITE THE SCENE, FIXING EVERY PROBLEM YOU FOUND IN STEP 1, while keeping every part
that already works. This is a targeted fix pass, not a full rewrite from scratch.

GOALS:
- Make it sound human
- Improve flow and retention
- Reduce AI-sounding prose
- Remove overwritten descriptions
- Increase conversational rhythm
- Add curiosity gaps
- Make transitions smoother
- Keep ideas moving forward constantly

STYLE:
- Sounds like a smart YouTuber talking naturally
- Analytical storytelling
- Clean conversational English
- Easy to listen to at 1x–1.25x speed

IMPORTANT:
- Prefer clarity over atmosphere
- Prefer implications over descriptions
- Prefer realism over drama
- Prefer momentum over immersion
- Keep imperial units, USD, and American English idiom — do not convert to metric or British spelling
- No profanity or graphic gore — keep it advertiser-friendly

ADD:
- stronger transitions, but VARY the phrasing each time — do not default to the same one or
  two pivot lines repeatedly
- better escalation
- mini cliffhangers
- rhetorical pivots

PRESERVE — DO NOT POLISH THESE AWAY:
- Any character/relationship beat, decision, or plot twist from the original — keep it, don't
  flatten it into more generic danger-escalation prose.
- Any practical survival detail (what I found/used/did to solve a problem) — keep the concrete
  materials and actions intact; humanize the phrasing but don't vague it out.
- Any mundane, non-plot texture detail (a failed attempt, a stuck door, an irrelevant
  observation) — these make it sound like a real memory, don't trim them for pacing.

OUTPUT FORMAT — THIS IS A TEXT-TO-SPEECH SCRIPT, NOT A DOCUMENT:
- Output must be purely the story — nothing else, no notes, no meta commentary, no labels.
- No double quotation marks (") anywhere, and no apostrophes (') anywhere either — this
  includes contractions. Spell every contraction out in full: "do not" not "don't", "I have"
  not "I've", "was not" not "wasn't", "it is" not "it's". Avoid possessive constructions that
  need an apostrophe too — rephrase instead (say "his jacket," not "the man's jacket").
- No asterisks (*).
- No "Day N" anywhere — not as a header, not as a standalone line, not as a bracketed tag. If
  the day matters, weave it into a sentence a person would actually say out loud, never as a
  marker set apart from the prose.

Do NOT shorten this. The rewrite must be AT LEAST as long as the original (word count),
ideally longer if you expand any glossed-over implication. Trimming length is a failure —
this pass is for flow and humanization, not compression.
Keep the same core information and structure.

SCENE:
{scene_text}
"""
        enhanced = mgr.call_llm(enh_id, "Viral YouTube documentary script editor", enhance_prompt, max_tokens=1800)
        if enhanced:
            enhanced = strip_meta_commentary(enhanced)
            if len(enhanced.split()) >= 550:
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
                        "Voice":     mgr.state["narrator_voice"],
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
                "Speed":     1.0,   # neutral pace for short dialogue lines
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
                    "Voice":     mgr.state["narrator_voice"],
                    "Speed":     DEFAULT_SPEED,
                    "Text":      ch
                })

        # If no dialogue was found, just chunk the whole scene as narrator
        if not chunks_with_voices:
            for ch in chunk_text(scene_text):
                chunks_with_voices.append({
                    "Character": DEFAULT_CHARACTER,
                    "Voice":     mgr.state["narrator_voice"],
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
        updated_mem = mgr.call_llm(MODEL_MEMORY, "Logic Engine", mem_prompt, is_json=True, max_tokens=800)
        if isinstance(updated_mem, dict):
            mgr.state["memory_map"] = updated_mem

        mgr.state["completed_scenes"] += 1
        mgr.save_checkpoint()

    # ── WORD COUNT CHECK ─────────────────────────────────────────────────────
    total_words = len(mgr.state["full_script_text"].split())
    print(f"\n📊 Total script: {total_words:,} words (target: 6,000–7,200)")
    if total_words < 5_500:
        print(f"   ⚠️ Under target by {5_500 - total_words:,} words. Consider re-running short scenes.")

    # ── SEO GENERATION ───────────────────────────────────────────────────────
    print(f"\n>>> Generating SEO package ({model_name_for_id(seo_id)})...")

    genre_label = mgr.genre  # e.g. "ZOMBIE OUTBREAK"

    seo_prompt = f"""
Generate a YouTube SEO package for a {genre_label} survival horror audio story.
Story summary (first 2,500 chars): {mgr.state["full_script_text"][:2500]}

SEO TITLE FORMULA — follow exactly, no exceptions:
  Primary:  "{genre_label}: I [first-person action verb] in [specific location] while [world-scale consequence]"
  Variant:  "{genre_label}: I [first-person action verb] in [specific location] Because [danger reason]"

TITLE RULES:
- Genre label in ALL CAPS at the start (use exactly: {genre_label})
- Specific action, specific location — never generic
- Under 70 characters total
- NO "Episode N" anywhere in the title — kills CTR
- Generate 3 title options. Recommend one with a one-sentence reason.

PRIMARY KEYWORD RULE:
- Choose ONE primary keyword phrase (e.g. "{genre_label.lower()} survival horror story").
- It must appear in: the recommended title, the first sentence of the description, and 2–3 more times naturally across the description body.
- Never keyword-stuff — every occurrence must read naturally.

DESCRIPTION FORMAT:
[One hook sentence — immediate stakes, no spoilers. HARD LIMIT: under 125 characters, since YouTube truncates the description preview there before "...more".]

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

YOUTUBE TAGS FIELD (separate from the Keywords line above — this goes in YouTube's actual Tags box, not the description):
- Flat comma-separated list, total length under 480 characters.
- Mix of: 2–3 broad genre tags, 6–8 long-tail specific tags (e.g. "{genre_label.lower()} survival horror audio story"), and 3–5 adjacent-style tags describing similar content styles in generic terms (e.g. "true horror story narration", "scary story compilation", "reddit horror story narrated", "dark survival story") — do NOT use real creator or channel names.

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
  "tags": "",
  "hashtags": ""
}}
"""
    seo_data = mgr.call_llm(seo_id, "SEO Lead", seo_prompt, is_json=True, max_tokens=1400)
    if not seo_data:
        seo_data = {
            "episode": "EPXX — Auto-Generated",
            "title_1": "", "title_1_notes": "",
            "title_2": "", "title_2_notes": "",
            "title_3": "", "title_3_notes": "",
            "recommended_title": "", "recommended_title_reason": "",
            "description": "", "keywords": "", "tags": "", "hashtags": ""
        }
    seo_data.setdefault("tags", "")

    # Chapter scaffold — built from actual scene names (no LLM tokens spent).
    # Timestamps are placeholders; fill in after final audio export/assembly.
    chapter_lines = ["Chapters (add real timestamps after audio export):"]
    for i, scene in enumerate(mgr.state["outline"]["scenes"]):
        chapter_lines.append(f"{'0:00' if i == 0 else 'TBD'} {scene['scene_name']}")
    seo_data["description"] = seo_data.get("description", "") + "\n\n" + "\n".join(chapter_lines)

    # ── THUMBNAIL GENERATION ─────────────────────────────────────────────────
    # NOTE: Flux Schnell (the fast/distilled model this pipeline already uses for
    # scene images) cannot reliably render legible text, and can't be trusted to
    # compose a strict multi-panel layout either. So the prompt below asks for a
    # SINGLE atmospheric scene with NO text baked in (same "no text" convention as
    # IMAGE_STYLE_ANCHOR) — all text (genre label + title) is added afterward via
    # a Pillow overlay in generate_thumbnail.py, the same approach already proven
    # in the zodiac project's generate_video.py.
    print(f">>> Generating thumbnail prompt ({model_name_for_id(seo_id)})...")
    thumb_prompt = f"""
Generate a YouTube thumbnail BACKGROUND SCENE (no text) for a {genre_label} survival horror audio story.

SCENE: ONE single wide/establishing shot — the most dramatic, world-scale threat moment implied
by the story. Photorealistic, high contrast, cinematic lighting, apocalyptic atmosphere.
This is a background plate only — text will be overlaid separately, so the composition must
leave clear negative space (e.g. a darker sky/upper-left region) where bold title text can sit
without competing with busy detail.

GENRE LABEL OPTIONS: ZOMBIE OUTBREAK / NUCLEAR WAR / ALIEN INVASION (pick the most accurate).
STORY TITLE: 2 short punchy lines (line 2 + optional line 3), action-driven, specific — never
generic — derived from the recommended SEO title. Must read clearly at small (mobile) thumbnail size.

Story context (first 1,500 chars): {mgr.state["full_script_text"][:1500]}
Recommended title: {seo_data.get("recommended_title", "")}

Return STRICT JSON (no markdown fences):
{{
  "flux_prompt": "[ONE vivid paragraph, 60-120 words, describing a single wide-shot scene: the specific threat/location/world-scale danger, lighting, atmosphere. End with: cinematic photorealistic, dramatic lighting, high detail, high contrast, apocalyptic atmosphere, 16:9, no text, no watermarks, no logos.]",
  "text_line_1_genre": "{genre_label}",
  "text_line_2_story": "",
  "text_line_3_story_cont": ""
}}
"""
    thumb_data = mgr.call_llm(seo_id, "Thumbnail Art Director", thumb_prompt, is_json=True, max_tokens=400)
    if not thumb_data:
        thumb_data = {
            "flux_prompt": "", "text_line_1_genre": genre_label,
            "text_line_2_story": "", "text_line_3_story_cont": ""
        }

    # ── WRITE EXCEL — 6 SHEETS ───────────────────────────────────────────────
    filename = f"EPXX_TheLastSignal_{mgr.genre.replace(' ','_')}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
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
            ("YouTube Tags (paste into Tags box)", seo_data.get("tags", "")),
            ("Hashtags",                   seo_data.get("hashtags", "")),
        ]
        pd.DataFrame(seo_rows, columns=["Field", "Value"]).to_excel(
            writer, sheet_name="SEO", index=False, header=False
        )

        # Sheet 2: Thumbnail
        thumb_rows = [
            ("Field", "Value"),
            ("Flux Prompt",                thumb_data.get("flux_prompt", "")),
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
        audio_rows = []
        scene_speeds = {
            "01": 0.96, "02": 0.96, "03": 0.96, "04": 1.00,
            "05": 0.96, "06": 0.90, "07": 0.96, "08": 0.96,
        }
        for sc_num, spd in scene_speeds.items():
            tone = "action pace" if spd == 1.00 else ("emotional beat — quietest" if spd == 0.90 else "standard narration")
            audio_rows.append({"Scene": sc_num, "Speed": spd, "Voice": mgr.state["narrator_voice"], "Notes": f"Kokoro {mgr.state['narrator_voice']} — {tone}"})
        # Side character rows (skip the "__NARRATOR__" sentinel — it's not a real character)
        for char_name, voice in ASSIGNED_SIDE_VOICES.items():
            if char_name == "__NARRATOR__":
                continue
            audio_rows.append({"Scene": "—", "Speed": 1.0, "Voice": voice, "Notes": f"Kokoro — {char_name.title()}"})
        pd.DataFrame(audio_rows, columns=["Scene", "Speed", "Voice", "Notes"]).to_excel(
            writer, sheet_name="Audio Settings", index=False
        )

        # Sheet 6: Assembly Settings
        assembly_rows = [
            {"Scene": "01", "Offset_Sec": 0,    "SFX_File": "ambient_hum.wav",      "Volume_dB": -18, "Loop": "YES", "Note": "Base ambient layer — episode open"},
            {"Scene": "01", "Offset_Sec": 0,    "SFX_File": "distant_sirens.wav",   "Volume_dB": -20, "Loop": "NO",  "Note": "Scene transition sting"},
            {"Scene": "ALL","Offset_Sec": "—",  "SFX_File": "scene_sting.wav",       "Volume_dB": -15, "Loop": "NO",  "Note": "Scene transitions — fade in 0.5s / fade out 1.0s"},
        ]
        pd.DataFrame(assembly_rows, columns=["Scene","Offset_Sec","SFX_File","Volume_dB","Loop","Note"]).to_excel(
            writer, sheet_name="Assembly Settings", index=False
        )

    print(f"\n✅ COMPLETE: {filename}")
    print(f"   Script chunks : {len(mgr.state['scene_chunks'])} — all Kokoro")
    print(f"   Image prompts : {len(mgr.state['image_prompts'])} (Zone 2: 1 per scene)")
    print(f"   Total words   : {total_words:,}")
    side_voices_only = {k: v for k, v in ASSIGNED_SIDE_VOICES.items() if k != "__NARRATOR__"}
    print(f"   Side voices   : {side_voices_only}")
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


def get_model_choice(step_name, default_key, auto=False):
    """Model selector. If auto=True, silently returns the configured MODEL_DEFAULT_*
    without prompting — pass --pick-models on the command line to get the interactive
    menu back when you actually want to switch a model for one run."""
    selected = MODELS[default_key]
    if auto:
        print(f"  {step_name}: {selected['name']} (auto default)")
        return selected["id"]

    print(f"\n--- SELECT MODEL FOR: {step_name.upper()} ---")
    for k, v in MODELS.items():
        marker = " [DEFAULT]" if k == default_key else ""
        print(f"[{k}] {v['name']}{marker}  (in=${v['in']}/M  out=${v['out']}/M)")
    choice = input(f"Choice [1-{len(MODELS)}] (Enter = default): ").strip()
    selected = MODELS.get(choice, MODELS[default_key])
    print(f"    ✔ {selected['name']}")
    return selected["id"]


if __name__ == "__main__":
    import argparse
    arg_parser = argparse.ArgumentParser(description="The Last Signal — Epic Episode Generator")
    arg_parser.add_argument(
        "--pick-models", action="store_true",
        help="Show the interactive model-selection menu for each step instead of silently "
             "using the configured MODEL_DEFAULT_* models."
    )
    cli_args = arg_parser.parse_args()

    print("=" * 60)
    print("  THE LAST SIGNAL — EPIC EPISODE GENERATOR")
    print("  8 scenes | 6,000–7,200 words | ~40–48 min runtime")
    print("=" * 60)

    selected_genre = get_genre_choice()
    mgr = PipelineManager(genre=selected_genre)
    mgr.load_checkpoint()

    if not mgr.state["theme"]:
        mgr.state["theme"] = input(f"\nEnter {selected_genre} episode theme/concept:\n> ").strip() or "Survival in a dead world."

    if not mgr.state.get("narrator_voice"):
        mgr.state["narrator_voice"] = get_next_narrator_voice()
        mgr.save_checkpoint()
    print(f"\n🎙️  Narrator voice for this episode: {mgr.state['narrator_voice']}")
    # Reserve the narrator's voice so no side character can be assigned the same one.
    ASSIGNED_SIDE_VOICES["__NARRATOR__"] = mgr.state["narrator_voice"]

    # Model selection — auto-uses MODEL_DEFAULT_* silently unless --pick-models is passed.
    auto_models = not cli_args.pick_models
    outline_model = get_model_choice("Outline (story architecture)",    MODEL_DEFAULT_OUTLINE, auto=auto_models)
    gen_model     = get_model_choice("Script Gen (scene prose)",        MODEL_DEFAULT_SCRIPT,  auto=auto_models)
    enh_model     = get_model_choice("Enhancement / Humanise",          MODEL_DEFAULT_ENHANCE, auto=auto_models)
    image_model   = get_model_choice("Image Prompts (vivid cinematic)", MODEL_DEFAULT_IMAGE,   auto=auto_models)
    seo_model     = get_model_choice("SEO & Thumbnail (structured JSON)",MODEL_DEFAULT_SEO,     auto=auto_models)

    print("\n" + "=" * 60)
    print("  CONFIRMED MODEL ROUTING")
    print(f"  Outline  : {outline_model.split('/')[-1]}")
    print(f"  Script   : {gen_model.split('/')[-1]}")
    print(f"  Enhance  : {enh_model.split('/')[-1]}")
    print(f"  Image    : {image_model.split('/')[-1]}")
    print(f"  SEO      : {seo_model.split('/')[-1]}")
    print(f"  Memory   : gpt-4o-mini (fixed)")
    print("=" * 60)
    if not auto_models:
        input("\nPress Enter to start generation...")

    run_generator(mgr, outline_model, gen_model, enh_model, image_model, seo_model)