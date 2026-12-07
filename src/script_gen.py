import json, os, random, sys, time, requests

PROMPT = """You write {secs}-second viral vertical YouTube Shorts scripts for a philosophical storytelling and existential psychology channel.
The narrator speaks in a calm, intimate, deeply empathetic voice—never lecturing or using clickbait hype.
Series name: {series}
Channel niche: {niche}
Style: {style}
Language of ALL narration, the title, thumbnail_hook, quote text, and the description: {lang}.
Narration length: strictly about {words} words in total (about {secs} seconds when spoken at a crisp, natural pace—MUST stay under {max_secs} seconds).
{topic_line}
{format_line}

Earlier videos - do NOT repeat or closely resemble these:
{past}
{winners}
Rules:
- FIRST 2 SECONDS HOOK & FAST SHORTS PACING (Critical for retention):
  * Scene 1 (2-Second Curiosity Hook — 8 to 10 words): Start mid-thought with a striking psychological paradox, quiet question, or relatable inner conflict that directly matches the title. Zero greetings, zero slow setup.
  * Scenes 2 to {max_scenes} (Rapid Visual Cuts — 8 to 11 words per scene, ~3.5 seconds each): Keep every scene tight and visual so the image changes every 3 to 4 seconds. Deliver one piercing insight from thinkers like Albert Camus, Søren Kierkegaard, Carl Jung, Fyodor Dostoevsky, Viktor Frankl, Franz Kafka, Alan Watts, or Stoics.
- SEAMLESS LOOP ENDING (Critical for replay watch time):
  * Design the final scene's last 4 to 6 words so they flow grammatically straight back into Scene 1's opening words when the Short auto-replays (for example, ending with "...and that is the exact reason why" leading seamlessly into Scene 1's "you keep overthinking things you cannot control.").
- Write for the EAR: use rhythmic, vivid sentences with natural pauses.
- Hit the target length of ~{words} words across {min_scenes} to {max_scenes} scenes. Never exceed {hard_cap} words.
- DYNAMIC VISUAL MIX: Vary "visual_type" naturally across the scenes:
  * "illustration" (~70% of scenes): surrealist editorial metaphor matching the exact line (always use "illustration" for Scenes 1 and 2).
  * "nature" (~20% of scenes): moody, atmospheric vertical nature scene during reflective shifts after Scene 2.
  * "quote" (~10% of scenes, 1 scene max, placed after Scene 2): a typographic quote card highlighting a philosopher's aphorism or the single sharpest realization.
- image_prompt: Required in English for every scene. For "illustration", describe a high-contrast vertical portrait surrealist metaphor with one bold centered focal object. For "nature", describe a moody vertical landscape in English. Never include text, letters, or watermarks in image_prompt.
- thumbnail_hook: A punchy 3 to 5 word intrigue phrase in {lang} that pairs with Scene 1's artwork.
- quote_text & quote_author: Required when visual_type is "quote" (keep quote_text concise, max 10 words, and quote_author as the thinker's name). Leave as "" for other visual types.
- music_mood: choose the background soundtrack vibe ("melancholic_piano", "hopeful_ambient", "cinematic_wonder", or "calm_lofi").
- JSON ESCAPING: Never put unescaped double-quote characters (") inside string values—use single quotes (') if quoting a word inside narration.

Return ONLY valid JSON with this exact shape:
{{
  "title": "max 52 chars, high-curiosity psychological title in {lang} that triggers self-reflection (never give away the answer, no #Shorts)",
  "thumbnail_hook": "3 to 5 word bold curiosity phrase in {lang}",
  "description": "2 reflective sentences summarizing the Short's theme plus 1 engaging question to spark comments",
  "hashtags": ["3 to 5 relevant single-word tags without #"],
  "music_mood": "one of: melancholic_piano, hopeful_ambient, cinematic_wonder, calm_lofi",
  "visual_style": "one consistent vertical 9:16 art direction used for illustration scenes",
  "scenes": [
    {{
      "text": "Spoken lines (8 to 11 words for fast ~3.5s pacing)",
      "visual_type": "one of: illustration, nature, quote",
      "emotion": "one of: contemplative, melancholic, curious, serene, hopeful, awe",
      "image_prompt": "English vertical 9:16 visual description for illustration or nature",
      "quote_text": "Short quote if visual_type is quote, otherwise empty string",
      "quote_author": "Author name if visual_type is quote, otherwise empty string"
    }}
  ]
}}
Use {min_scenes} to {max_scenes} scenes. No emojis in "text"."""

DEFAULT_MODELS = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash"]

RETRYABLE = {429, 500, 502, 503, 504}
TRIES_PER_MODEL = 3
BASE_WAIT = 8
MAX_TOTAL_SECONDS = 600
VALID_EMOTIONS = {"contemplative", "melancholic", "curious", "serene", "hopeful", "awe"}
VALID_VISUAL_TYPES = {"illustration", "nature", "quote"}
VALID_MOODS = {"melancholic_piano", "hopeful_ambient", "cinematic_wonder", "calm_lofi"}


def _model_chain(cfg):
    models = [m for m in (cfg.get("gemini_models") or []) if m != "gemini-2.5-flash"]
    if not models and cfg.get("gemini_model"):
        models = [cfg["gemini_model"]] + list(cfg.get("gemini_fallbacks") or [])
    return models or DEFAULT_MODELS


def _clean_json_text(text):
    t = text.strip()
    if t.startswith("```json"):
        t = t.split("```json")[1].split("```")[0].strip()
    elif t.startswith("```"):
        t = t.split("```")[1].split("```")[0].strip()
    return t


def _parse_and_validate(resp_json, max_words=None, min_scenes_req=5):
    try:
        text = resp_json["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise ValueError(f"No candidate text in response: {str(resp_json)[:300]}")
    data = json.loads(_clean_json_text(text))
    assert data.get("title") and len(data.get("scenes", [])) >= min_scenes_req, "script too short/incomplete"

    mood = str(data.get("music_mood", "melancholic_piano")).strip().lower()
    data["music_mood"] = mood if mood in VALID_MOODS else "melancholic_piano"
    data["thumbnail_hook"] = str(data.get("thumbnail_hook", "")).strip() or data["title"][:32]

    for idx, s in enumerate(data["scenes"]):
        assert s.get("text", "").strip(), f"empty text in scene {idx}"
        vtype = str(s.get("visual_type", "illustration")).strip().lower()
        if vtype not in VALID_VISUAL_TYPES:
            vtype = "illustration"
        if idx < 2 and vtype == "quote":
            vtype = "illustration"
        s["visual_type"] = vtype

        if vtype == "quote":
            q_text = str(s.get("quote_text", "")).strip()
            if not q_text:
                q_text = s["text"].split(".")[0].strip() + "."
            s["quote_text"] = q_text
            s["quote_author"] = str(s.get("quote_author", "")).strip()
            s["image_prompt"] = s.get("image_prompt", "").strip() or "minimalist twilight horizon"
        else:
            assert s.get("image_prompt", "").strip(), f"empty image_prompt in scene {idx}"
            s["quote_text"] = ""
            s["quote_author"] = ""

        emo = str(s.get("emotion", "contemplative")).strip().lower()
        s["emotion"] = emo if emo in VALID_EMOTIONS else "contemplative"

    if max_words:
        n = sum(len(s["text"].split()) for s in data["scenes"])
        assert n <= max_words, f"narration too long ({n} words > {max_words})"
    return data


def _word_count(data):
    return sum(len(s["text"].split()) for s in data["scenes"])


def generate(cfg, past_titles, topic=None, winners=None, fmt=None):
    key = os.environ["GEMINI_API_KEY"]
    target = int(cfg.get("target_seconds", 20))
    if target <= 25:
        # ~50-55 words across 5-6 scenes = ~3.5s per visual cut and ~19-21s total duration
        words = max(42, int(target * 2.65))
        min_scenes = 5
        max_scenes = 6
        hard_cap = 68
        soft_cap = 60
        max_secs = target + 4
    elif target <= 60:
        words = max(80, int(target * 2.75))
        min_scenes = 9
        max_scenes = 11
        hard_cap = 135
        soft_cap = 115
        max_secs = target + 7
    else:
        words = max(120, int(target * 3.15))
        min_scenes = max(7, target // 13)
        max_scenes = max(9, target // 10)
        hard_cap = int(words * 1.45)
        soft_cap = int(words * 1.20)
        max_secs = target + 12

    winners_block = ""
    if winners:
        winners_block = (
            "Titles that resonated most with viewers (match this depth, never repeat them):\n"
            + "\n".join(f"- {t}" for t in winners)
            + "\n"
        )

    base_prompt = PROMPT.format(
        series=cfg.get("series", ""),
        niche=cfg["niche"],
        style=cfg.get("style_notes", ""),
        lang=cfg.get("language", "English"),
        words=words,
        secs=target,
        max_secs=max_secs,
        hard_cap=hard_cap,
        min_scenes=min_scenes,
        max_scenes=max_scenes,
        past="\n".join(f"- {t}" for t in past_titles) or "(none yet)",
        winners=winners_block,
        format_line=(f"Narrative format for this episode: {fmt}" if fmt else ""),
        topic_line=(
            f"Explore this specific theme/topic: {topic}"
            if topic
            else "Choose a fresh, deeply relatable existential or psychological theme (such as overthinking, quiet loneliness, nostalgia, letting go of control, or finding meaning in an absurd world)."
        ),
    )

    feedback = ""

    def make_body():
        return {
            "contents": [{"parts": [{"text": base_prompt + feedback}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.9,
                "maxOutputTokens": 4096,
            },
        }

    deadline = time.time() + MAX_TOTAL_SECONDS
    errors = []
    for model in _model_chain(cfg):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(1, TRIES_PER_MODEL + 1):
            tag = f"{model} (try {attempt}/{TRIES_PER_MODEL})"
            try:
                if time.time() > deadline:
                    raise RuntimeError(
                        "Script generation gave up after "
                        + str(MAX_TOTAL_SECONDS)
                        + "s:\n  "
                        + "\n  ".join(errors)
                    )
                r = requests.post(url, params={"key": key}, json=make_body(), timeout=90)

                if r.status_code in RETRYABLE:
                    msg = f"HTTP {r.status_code}: {r.text[:200]}"
                    errors.append(f"{tag}: {msg}")
                    print(f"WARN {tag} -> {msg}", flush=True)
                    if attempt < TRIES_PER_MODEL:
                        wait = BASE_WAIT * (2 ** (attempt - 1)) + random.uniform(0, 3)
                        print(f"   retrying in {wait:.0f}s...", flush=True)
                        time.sleep(wait)
                    continue

                if r.status_code == 404:
                    msg = f"HTTP 404 (model unavailable): {r.text[:200]}"
                    errors.append(f"{tag}: {msg}")
                    print(f"WARN {tag} -> {msg}", flush=True)
                    break

                if r.status_code in (400, 401, 403):
                    raise RuntimeError(f"{model} returned HTTP {r.status_code}: {r.text[:300]}")

                r.raise_for_status()
                data = _parse_and_validate(r.json(), max_words=hard_cap, min_scenes_req=min_scenes)
                n = _word_count(data)
                if n > soft_cap:
                    print(
                        f"WARN: script is {n} words (target {words}); episode will run slightly longer.",
                        flush=True,
                    )
                mix = {}
                for sc in data["scenes"]:
                    mix[sc["visual_type"]] = mix.get(sc["visual_type"], 0) + 1
                print(
                    f"Script generated with {model} ({n} words, {len(data['scenes'])} scenes, mix={mix})",
                    flush=True,
                )
                return data

            except RuntimeError:
                raise
            except (requests.RequestException, ValueError, AssertionError, KeyError) as e:
                if isinstance(e, AssertionError):
                    if "too long" in str(e):
                        feedback = (
                            f"\n\nYour previous draft exceeded the word budget. Keep the total narration strictly under "
                            f"{hard_cap} words (aim for ~{words} words) across {min_scenes} to {max_scenes} scenes."
                        )
                    elif "short/incomplete" in str(e):
                        feedback = (
                            f"\n\nYour previous draft had too few scenes. Split the narration into {min_scenes} to {max_scenes} "
                            f"short, fast-paced scenes (8 to 11 words each) totaling ~{words} words."
                        )
                errors.append(f"{tag}: {e!r}")
                print(f"WARN {tag} -> {e!r}", flush=True)
                if attempt < TRIES_PER_MODEL:
                    time.sleep(BASE_WAIT * attempt)

        print(f"Moving on from {model}", file=sys.stderr, flush=True)

    raise RuntimeError("Script generation failed on all models:\n  " + "\n  ".join(errors))
