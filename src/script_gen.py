import datetime, json, os, random, re, sys, time, requests

PROMPT = """You write {secs}-second viral vertical YouTube Shorts scripts for a high-retention live world intelligence, science, technology, and global affairs channel.
Today's date is {today}. {grounding_instruction}
The narrator speaks in a crisp, confident, documentary voice—never using clickbait lies or slow academic intros.
Series name: {series}
Channel niche: {niche}
Style: {style}
Language of ALL narration, the title, thumbnail_hook, quote text, and the description: {lang}.
Narration length: strictly about {words} words in total (about {secs} seconds when spoken at a crisp pace—MUST stay under {max_secs} seconds).
{topic_line}
{format_line}

Earlier videos - do NOT repeat or closely resemble these:
{past}
{winners}
Rules:
- FIRST 2 SECONDS PATTERN-INTERRUPT HOOK (Critical to stop viewers from swiping away):
  * Scene 1 (2-Second Hook — 8 to 10 words): Open immediately with a jaw-dropping live fact, concrete number, or direct "Right now..." / "You..." statement that triggers instant curiosity. Zero greetings, zero "Today we will talk about...".
  * Scenes 2 to {max_scenes} (Rapid Visual Cuts — 8 to 11 words per scene, ~3.5 seconds each): Keep every scene packed with concrete, verifiable real-world information so the visual changes every 3 to 4 seconds.
- SEAMLESS LOOP ENDING (Critical for replay watch time):
  * Design the final scene's last 4 to 6 words so they flow grammatically straight back into Scene 1's opening words when the Short auto-replays (for example, ending with "...and that is the exact reason why" leading seamlessly into Scene 1's "ninety-nine percent of the internet travels under the ocean.").
- Write for the EAR: use punchy, clear sentences with natural pauses. Never cite URLs or bracketed source numbers in the spoken text.
- Hit the target length of ~{words} words across {min_scenes} to {max_scenes} scenes. Never exceed {hard_cap} words.
- DYNAMIC VISUAL MIX: Vary "visual_type" naturally across the scenes:
  * "illustration" (~70% of scenes): cinematic, hyper-realistic visual depiction of the exact world event, technology, or object (always use "illustration" for Scenes 1 and 2).
  * "nature" (~20% of scenes): dramatic National Geographic style aerial or planetary shot when discussing Earth, climate, energy, or global scale.
  * "quote" (~10% of scenes, 1 scene max, placed after Scene 2): a clean data/fact card displaying one verified stat, milestone, or famous scientist/leader quote.
- image_prompt: Required in English for every scene. Describe a dramatic, high-contrast vertical 9:16 cinematic scene with one bold centered focal subject. Never include text, letters, numbers, or watermarks in image_prompt.
- thumbnail_hook: A punchy 3 to 5 word intrigue phrase in {lang} that pairs with Scene 1's artwork.
- quote_text & quote_author: Required when visual_type is "quote" (keep quote_text concise, max 10 words, and quote_author as the source/person). Leave as "" for other visual types.
- music_mood: choose the background soundtrack vibe ("cinematic_wonder", "hopeful_ambient", "melancholic_piano", or "calm_lofi").
- JSON ESCAPING: Never put unescaped double-quote characters (") inside string values—use single quotes (') if quoting inside narration.

Return ONLY valid JSON with this exact shape:
{{
  "title": "max 52 chars, high-curiosity factual title in {lang} that sparks instant interest (no #Shorts)",
  "thumbnail_hook": "3 to 5 word bold curiosity phrase in {lang}",
  "description": "2 informative sentences summarizing the live world fact plus 1 question to spark comments",
  "hashtags": ["3 to 5 relevant single-word tags without #"],
  "music_mood": "one of: cinematic_wonder, hopeful_ambient, melancholic_piano, calm_lofi",
  "visual_style": "one consistent vertical 9:16 cinematic visual direction",
  "scenes": [
    {{
      "text": "Spoken lines (8 to 11 words for fast ~3.5s pacing)",
      "visual_type": "one of: illustration, nature, quote",
      "emotion": "one of: curious, awe, contemplative, hopeful, serene, melancholic",
      "image_prompt": "English vertical 9:16 cinematic visual description",
      "quote_text": "Short stat or quote if visual_type is quote, otherwise empty string",
      "quote_author": "Source or person if visual_type is quote, otherwise empty string"
    }}
  ]
}}
Use {min_scenes} to {max_scenes} scenes. No emojis in "text"."""

DEFAULT_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash"]

RETRYABLE = {429, 500, 502, 503, 504}
TRIES_PER_MODEL = 3
BASE_WAIT = 8
MAX_TOTAL_SECONDS = 600
VALID_EMOTIONS = {"contemplative", "melancholic", "curious", "serene", "hopeful", "awe"}
VALID_VISUAL_TYPES = {"illustration", "nature", "quote"}
VALID_MOODS = {"melancholic_piano", "hopeful_ambient", "cinematic_wonder", "calm_lofi"}


def _model_chain(cfg):
    raw = [m for m in (cfg.get("gemini_models") or []) if m != "gemini-2.5-flash"]
    if not raw and cfg.get("gemini_model"):
        raw = [cfg["gemini_model"]] + list(cfg.get("gemini_fallbacks") or [])
    if not raw:
        raw = list(DEFAULT_MODELS)

    # Normalize deprecated gemini-3.5-flash alias to active gemini-3.6-flash without duplicates
    models = []
    for m in raw:
        normalized = "gemini-3.6-flash" if m == "gemini-3.5-flash" else m
        if normalized not in models:
            models.append(normalized)
    return models


def _api_keys():
    raw = os.environ.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEY", "")
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    if not keys:
        raise KeyError("GEMINI_API_KEY (or GEMINI_API_KEYS) environment variable is missing or empty")
    return keys


def _is_hard_quota_error(resp_text: str) -> bool:
    lowered = resp_text.lower()
    return (
        "limit: 0" in lowered
        or "check your plan and billing details" in lowered
        or "generate_content_free_tier_requests" in lowered
    )


def _clean_json_text(text):
    t = text.strip()
    if "```json" in t:
        t = t.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in t:
        t = t.split("```", 1)[1].split("```", 1)[0].strip()

    # Extract outermost JSON object in case search grounding prepends/appends commentary
    start = t.find("{")
    end = t.rfind("}")
    if start != -1 and end != -1 and end > start:
        t = t[start : end + 1]
    return t


def _strip_citations(text: str) -> str:
    # Remove any accidental [1], [2, 3] grounding markers from spoken TTS text
    return re.sub(r"\s*\[\d+(?:,\s*\d+)*\]", "", text).strip()


def _parse_and_validate(resp_json, max_words=None, min_scenes_req=5):
    try:
        parts = resp_json["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    except (KeyError, IndexError, TypeError):
        raise ValueError(f"No candidate text in response: {str(resp_json)[:300]}")
    data = json.loads(_clean_json_text(text))
    assert data.get("title") and len(data.get("scenes", [])) >= min_scenes_req, "script too short/incomplete"

    data["title"] = _strip_citations(str(data["title"]))
    data["description"] = _strip_citations(str(data.get("description", "")))
    mood = str(data.get("music_mood", "cinematic_wonder")).strip().lower()
    data["music_mood"] = mood if mood in VALID_MOODS else "cinematic_wonder"
    data["thumbnail_hook"] = _strip_citations(str(data.get("thumbnail_hook", "")).strip()) or data["title"][:32]

    for idx, s in enumerate(data["scenes"]):
        s["text"] = _strip_citations(str(s.get("text", "")))
        assert s["text"], f"empty text in scene {idx}"
        vtype = str(s.get("visual_type", "illustration")).strip().lower()
        if vtype not in VALID_VISUAL_TYPES:
            vtype = "illustration"
        if idx < 2 and vtype == "quote":
            vtype = "illustration"
        s["visual_type"] = vtype

        if vtype == "quote":
            q_text = _strip_citations(str(s.get("quote_text", "")).strip())
            if not q_text:
                q_text = s["text"].split(".")[0].strip() + "."
            s["quote_text"] = q_text
            s["quote_author"] = _strip_citations(str(s.get("quote_author", "")).strip())
            s["image_prompt"] = s.get("image_prompt", "").strip() or "dramatic earth horizon from orbit"
        else:
            assert s.get("image_prompt", "").strip(), f"empty image_prompt in scene {idx}"
            s["quote_text"] = ""
            s["quote_author"] = ""

        emo = str(s.get("emotion", "curious")).strip().lower()
        s["emotion"] = emo if emo in VALID_EMOTIONS else "curious"

    if max_words:
        n = sum(len(s["text"].split()) for s in data["scenes"])
        assert n <= max_words, f"narration too long ({n} words > {max_words})"
    return data


def _word_count(data):
    return sum(len(s["text"].split()) for s in data["scenes"])


def _generate_via_groq(prompt_text: str, hard_cap: int, min_scenes: int):
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not groq_key:
        return None
    r = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {groq_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": "llama-3.3-70b-versatile",
            "messages": [{"role": "user", "content": prompt_text}],
            "temperature": 0.85,
            "response_format": {"type": "json_object"},
        },
        timeout=60,
    )
    r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"]
    pseudo_gemini = {"candidates": [{"content": {"parts": [{"text": content}]}}]}
    return _parse_and_validate(pseudo_gemini, max_words=hard_cap, min_scenes_req=min_scenes)


def generate(cfg, past_titles, topic=None, winners=None, fmt=None):
    keys = _api_keys()
    target = int(cfg.get("target_seconds", 20))
    use_search = bool(cfg.get("enable_google_search", False))
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%B %d, %Y")

    if target <= 25:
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
            "Titles that resonated most with viewers (match this hook energy, never repeat them):\n"
            + "\n".join(f"- {t}" for t in winners)
            + "\n"
        )

    def build_prompt(with_search: bool) -> str:
        grounding_instruction = (
            "Use Google Search grounding to verify real, up-to-date global facts, recent breakthroughs, live statistics, or current world developments."
            if with_search
            else "Focus on verified, high-impact real-world facts, concrete numbers, scientific breakthroughs, and current global developments."
        )
        return PROMPT.format(
            today=today,
            grounding_instruction=grounding_instruction,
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
                f"Research and cover this live world topic: {topic}"
                if topic
                else "Cover a fascinating, current world development, scientific/space breakthrough, economic shift, or global infrastructure fact happening right now."
            ),
        )

    feedback = ""

    def make_body(with_search=False, with_json_mime=True):
        gen_cfg = {
            "temperature": 0.85,
            "maxOutputTokens": 4096,
        }
        if with_json_mime:
            gen_cfg["responseMimeType"] = "application/json"
        body = {
            "contents": [{"parts": [{"text": build_prompt(with_search) + feedback}]}],
            "generationConfig": gen_cfg,
        }
        if with_search:
            body["tools"] = [{"google_search": {}}]
        return body

    deadline = time.time() + MAX_TOTAL_SECONDS
    errors = []

    for key_idx, key in enumerate(keys, start=1):
        key_label = f"key#{key_idx}" if len(keys) > 1 else "key"
        search_allowed_for_key = use_search

        for model in _model_chain(cfg):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            search_active = search_allowed_for_key
            json_mime_active = True

            attempt = 0
            while attempt < TRIES_PER_MODEL:
                attempt += 1
                tag = f"{model} [{key_label}] (try {attempt}/{TRIES_PER_MODEL})"
                try:
                    if time.time() > deadline:
                        raise RuntimeError(
                            "Script generation gave up after "
                            + str(MAX_TOTAL_SECONDS)
                            + "s:\n  "
                            + "\n  ".join(errors)
                        )
                    r = requests.post(
                        url,
                        params={"key": key},
                        json=make_body(with_search=search_active, with_json_mime=json_mime_active),
                        timeout=90,
                    )

                    if r.status_code in RETRYABLE:
                        msg = f"HTTP {r.status_code}: {r.text[:600]}"
                        errors.append(f"{tag}: {msg}")
                        print(f"WARN {tag} -> {msg}", flush=True)

                        # Free-tier keys return HTTP 429 when google_search grounding is attached;
                        # immediately strip search grounding and retry without wasting sleep time.
                        if r.status_code == 429 and search_active:
                            print(
                                f"INFO {model}: disabling google_search grounding on Free Tier and retrying immediately",
                                flush=True,
                            )
                            search_active = False
                            search_allowed_for_key = False
                            json_mime_active = True
                            attempt -= 1
                            continue

                        # Skip remaining sleeps if this model/key has limit: 0 or exhausted daily quota
                        if r.status_code == 429 and _is_hard_quota_error(r.text):
                            print(f"WARN {model}: hard quota/billing 429; moving to next model.", flush=True)
                            break

                        if attempt < TRIES_PER_MODEL:
                            wait = BASE_WAIT * (2 ** (attempt - 1)) + random.uniform(0, 3)
                            print(f"   retrying in {wait:.0f}s...", flush=True)
                            time.sleep(wait)
                        continue

                    if r.status_code == 400 and search_active and json_mime_active:
                        print(
                            f"WARN {tag} -> HTTP 400 with search+JSON mime; retrying with search + text JSON",
                            flush=True,
                        )
                        json_mime_active = False
                        attempt -= 1
                        continue

                    if r.status_code == 404:
                        msg = f"HTTP 404 (model unavailable): {r.text[:300]}"
                        errors.append(f"{tag}: {msg}")
                        print(f"WARN {tag} -> {msg}", flush=True)
                        break

                    if r.status_code in (400, 401, 403):
                        raise RuntimeError(f"{model} returned HTTP {r.status_code}: {r.text[:400]}")

                    r.raise_for_status()
                    resp_json = r.json()
                    data = _parse_and_validate(resp_json, max_words=hard_cap, min_scenes_req=min_scenes)
                    n = _word_count(data)
                    if n > soft_cap:
                        print(
                            f"WARN: script is {n} words (target {words}); episode will run slightly longer.",
                            flush=True,
                        )
                    mix = {}
                    for sc in data["scenes"]:
                        mix[sc["visual_type"]] = mix.get(sc["visual_type"], 0) + 1
                    grounded = bool(
                        resp_json.get("candidates", [{}])[0]
                        .get("groundingMetadata", {})
                        .get("webSearchQueries")
                    )
                    print(
                        f"Script generated with {model} ({n} words, {len(data['scenes'])} scenes, mix={mix}, live_search={grounded})",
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

    # Optional zero-downtime fallback if GROQ_API_KEY is configured in GitHub Secrets
    if os.environ.get("GROQ_API_KEY", "").strip():
        try:
            print("All Gemini models quota-limited; falling back to Groq (llama-3.3-70b-versatile)...", flush=True)
            data = _generate_via_groq(build_prompt(with_search=False) + feedback, hard_cap, min_scenes)
            if data:
                n = _word_count(data)
                print(f"Script generated with Groq fallback ({n} words, {len(data['scenes'])} scenes)", flush=True)
                return data
        except Exception as groq_err:
            errors.append(f"Groq fallback: {groq_err!r}")
            print(f"WARN Groq fallback -> {groq_err!r}", flush=True)

    raise RuntimeError("Script generation failed on all models:\n  " + "\n  ".join(errors))
