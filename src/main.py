import datetime, inspect, os, pathlib, random, shutil, subprocess, sys, traceback, yaml
from PIL import Image
from . import script_gen, tts, imagegen, videogen, render, upload, state, character, cta

try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

LANGS = {
    "hi": ("Hindi", "hi-IN-SwaraNeural"),
    "en": ("English", "en-US-BrianMultilingualNeural"),
    "es": ("Spanish", "es-ES-AlvaroNeural"),
}

PHILOSOPHICAL_LOOK = (
    "cinematic hyper-realistic editorial photography, dramatic chiaroscuro lighting, "
    "rich deep shadows and vibrant golden-cyan highlights, sharp central focal subject, "
    "85mm prime lens, crystal clear 4K HD detail, razor-sharp focus, crisp textures, "
    "vertical 9:16, portrait composition, no text, no captions, no logos"
)

NATURE_LOOK = (
    "dramatic National Geographic style nature photography, aerial perspective, "
    "storm light over ocean or mountains, crystal clear 4K HD detail, razor-sharp focus, "
    "vivid natural colors, vertical 9:16, portrait composition, no text, no people, no logos"
)


def summary(msg):
    """Print, and also show on the GitHub run summary page so skips/uploads are visible."""
    print(msg, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(msg + "\n")


def pick_topic(st):
    """Manual TOPIC (workflow input) wins. Otherwise pick an unused line from topics.txt."""
    manual = os.environ.get("TOPIC", "").strip()
    if manual:
        return manual
    topic_file = pathlib.Path("topics.txt")
    if not topic_file.exists():
        return None
    lines = [l.strip() for l in topic_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    used = set(st.get("used_topics", []))
    fresh = [l for l in lines if l not in used]
    if not fresh:
        return None
    topic = random.choice(fresh)
    print(f"Selected unused topic from list: {topic} ({len(fresh)} left)")
    return topic


def pick_format(cfg, st):
    """Rotate the narrative format on every upload so consecutive episodes feel distinct."""
    fmts = cfg.get("formats") or []
    if not fmts:
        return None
    return fmts[len(st.get("videos", [])) % len(fmts)]


IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def next_free_slot(cfg, st, min_lead_min=60, horizon_hours=36):
    """Find the next public-release slot that is not already taken."""
    times = cfg.get("publish_times_ist") or []
    if not times or not cfg.get("schedule_publish", True):
        return "off", None
    now = datetime.datetime.now(datetime.timezone.utc)
    earliest = now + datetime.timedelta(minutes=min_lead_min)
    latest = now + datetime.timedelta(hours=horizon_hours)
    taken = {v.get("publish_at") for v in st.get("videos", []) if v.get("publish_at")}
    free = []
    for day in range(3):
        d = (now.astimezone(IST) + datetime.timedelta(days=day)).date()
        for hhmm in times:
            hh, mm = (int(x) for x in str(hhmm).split(":"))
            slot = datetime.datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST).astimezone(
                datetime.timezone.utc
            )
            iso = slot.strftime("%Y-%m-%dT%H:%M:%SZ")
            if earliest <= slot <= latest and iso not in taken:
                free.append(iso)
    return ("slot", min(free)) if free else ("full", None)


def ist_label(iso):
    dt = datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(IST).strftime("%d %b %H:%M IST")


def _emergency_frame(dest_file: str) -> str:
    """Create a clean dark-slate fallback frame if Scene 1 visual generation fails."""
    jpg_path = str(pathlib.Path(dest_file).with_suffix(".jpg"))
    img = Image.new("RGB", (render.W, render.H), (20, 26, 36))
    img.save(jpg_path, format="JPEG", quality=95)
    return jpg_path


def _extract_thumbnail_source(media_paths: list[str], work: pathlib.Path) -> str | None:
    """Return the first JPG visual, or extract frame 1 from the first MP4 clip."""
    first_still = next((p for p in media_paths if p.lower().endswith(".jpg")), None)
    if first_still and os.path.exists(first_still):
        return first_still
    if not media_paths:
        return None
    extracted = work / "thumb_src.jpg"
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", media_paths[0], "-vframes", "1", "-q:v", "2", str(extracted)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if extracted.exists():
            return str(extracted)
    except Exception:
        pass
    return None


def make_one(cfg, st, dry_run):
    selected_topic = pick_topic(st)
    fmt = pick_format(cfg, st)
    print(f"Format: {fmt}")
    data = script_gen.generate(cfg, state.past_titles(st), selected_topic, state.top_titles(), fmt)

    base_style = cfg.get("cartoon_style", "").strip()
    look = cfg.get("visual_style") or PHILOSOPHICAL_LOOK
    nature_look = cfg.get("nature_style") or NATURE_LOOK
    data["visual_style"] = (base_style + ", " if base_style else "") + look

    char_cfg = cfg.get("character") or {}
    use_char = bool(char_cfg.get("enabled"))
    backend = str(cfg.get("video_backend", "omni")).strip().lower()
    aspect_ratio = "9:16" if render.H > render.W else "16:9"

    scenes = data["scenes"]
    print(f"Title: {data['title']}  ({len(scenes)} scenes, backend={backend})")

    work = pathlib.Path("work")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()

    narration = " ".join(s["text"].strip() for s in scenes)
    audio = work / "voice.mp3"
    voice = cfg["voice"]
    rate = cfg.get("voice_rate", "+6%")
    pitch = cfg.get("voice_pitch", "+0Hz")

    try:
        words, dur = tts.synthesize(narration, voice, str(audio), rate, pitch)
    except Exception as e:
        print(
            f"WARN: voice '{voice}' failed ({e!r}); falling back to en-US-BrianMultilingualNeural.",
            file=sys.stderr,
            flush=True,
        )
        words, dur = tts.synthesize(narration, "en-US-BrianMultilingualNeural", str(audio), rate, pitch)
    print(f"Narration: {dur:.1f}s")

    if not words:
        toks = narration.split()
        step = dur / max(len(toks), 1)
        words = [(w, i * step, (i + 1) * step) for i, w in enumerate(toks)]

    durs = render.scene_durations(scenes, words, dur)
    seed = int.from_bytes(os.urandom(3), "big")
    media_paths = []
    for i, (s, scene_dur) in enumerate(zip(scenes, durs)):
        vtype = s.get("visual_type", "illustration")
        print(f"Generating visual {i + 1}/{len(scenes)} [{vtype}, {scene_dur:.1f}s]")
        try:
            if backend == "omni":
                dest_file = str(work / f"clip{i}.mp4")
                media = videogen.generate_clip(
                    s["image_prompt"],
                    data["visual_style"],
                    dest_file,
                    seed=seed + i,
                    duration_sec=scene_dur,
                    aspect_ratio=aspect_ratio,
                    resolution=cfg.get("omni_resolution", "1080p"),
                    model=cfg.get("omni_model", "gemini-omni-1.2-flash"),
                    delay=float(cfg.get("omni_delay_seconds", 2)),
                    visual_type=vtype,
                    quote_text=s.get("quote_text", ""),
                    quote_author=s.get("quote_author", ""),
                    nature_style=nature_look,
                    fallback_to_image=bool(cfg.get("omni_fallback_images", True)),
                    width=render.W,
                    height=render.H,
                    image_model=cfg.get("image_model", "flux"),
                    image_delay=int(cfg.get("image_delay_seconds", 16)),
                )
            else:
                dest_file = str(work / f"img{i}.jpg")
                media = imagegen.generate(
                    s["image_prompt"],
                    data["visual_style"],
                    dest_file,
                    seed=seed + i,
                    model=cfg.get("image_model", "flux"),
                    delay=cfg.get("image_delay_seconds", 16),
                    width=render.W,
                    height=render.H,
                    visual_type=vtype,
                    quote_text=s.get("quote_text", ""),
                    quote_author=s.get("quote_author", ""),
                    nature_style=nature_look,
                )
            if not media or not os.path.exists(str(media)):
                raise RuntimeError(f"Visual {i + 1} returned invalid path: {media!r}")
        except Exception as e:
            print(
                f"WARN: visual {i + 1} failed ({e!r}); using fallback visual.",
                file=sys.stderr,
                flush=True,
            )
            media = media_paths[-1] if media_paths else _emergency_frame(str(work / f"img{i}.jpg"))
        media_paths.append(str(media))

    char_pattern = None
    if use_char:
        n_frames = int(dur * render.FPS) + 2
        levels = character.mouth_levels(audio, render.FPS, n_frames)
        size = int(char_cfg.get("size", 180))
        char_pattern = character.render_frames(
            levels,
            work / "char",
            render.FPS,
            size=size,
            scenes=scenes,
            scene_durs=durs,
            image_paths=media_paths,
        )
        print(f"Ambient orb frames: {n_frames}", flush=True)

    cta_cfg = cfg.get("cta") or {}
    cta_png = None
    if cta_cfg.get("enabled"):
        cta_png = pathlib.Path(cta.make_cta(work / "cta.png"))

    final = render.render(
        scenes,
        media_paths,
        audio,
        words,
        dur,
        work,
        char_pattern=pathlib.Path(char_pattern) if char_pattern else None,
        char_size=int(char_cfg.get("size", 180)),
        char_bottom=int(char_cfg.get("bottom_margin", 400)),
        cta_png=cta_png,
        cta_mode=cta_cfg.get("mode", "end"),
        cta_seconds=float(cta_cfg.get("seconds", 4)),
        cta_bottom=int(cta_cfg.get("bottom_margin", 400)),
        durs=durs,
        subtitles=bool(cfg.get("subtitles", True)),
        music_mood=data.get("music_mood"),
        music_volume=float(cfg.get("music_volume", 0.13)),
    )

    thumb_path = None
    thumb_src = _extract_thumbnail_source(media_paths, work)
    if thumb_src and hasattr(imagegen, "make_thumbnail"):
        try:
            thumb_path = imagegen.make_thumbnail(
                thumb_src,
                data.get("thumbnail_hook") or data["title"],
                str(work / "thumb.jpg"),
            )
        except Exception as e:
            print(f"WARN: thumbnail generation skipped ({e!r})", file=sys.stderr, flush=True)

    is_short = dur <= 180 and render.W < render.H
    tags = data.get("hashtags", []) + cfg.get("extra_tags", [])
    hashtags = " ".join("#" + t.replace(" ", "") for t in tags[:6])
    if is_short:
        hashtags += " #Shorts"

    parts = [data["description"]]
    if cfg.get("disclosure_line"):
        parts.append(cfg["disclosure_line"])
    parts.append(hashtags.strip())
    desc = "\n\n".join(parts)

    title = data["title"]
    if is_short and "#shorts" not in title.lower():
        title = f"{title} #Shorts"

    if dry_run:
        out = pathlib.Path("out")
        out.mkdir(exist_ok=True)
        shutil.copy(final, out / "preview.mp4")
        if thumb_path and os.path.exists(thumb_path):
            shutil.copy(thumb_path, out / "thumb.jpg")
        summary(f"DRY RUN: saved out/preview.mp4 for '{title}', skipping upload.")
        return

    mode, slot = next_free_slot(cfg, st)
    force = os.environ.get("FORCE_RUN", "").lower() in ("1", "true", "yes")
    if mode == "full" and not force:
        summary("All publish slots in the next 36 hours are taken. Video was not uploaded.")
        return

    publish_at = slot if mode == "slot" else None
    upload_kwargs = {
        "made_for_kids": bool(cfg.get("made_for_kids", False)),
        "publish_at": publish_at,
    }
    if "thumbnail_path" in inspect.signature(upload.upload).parameters:
        upload_kwargs["thumbnail_path"] = thumb_path

    vid = upload.upload(
        final,
        title,
        desc,
        tags,
        cfg.get("privacy", "public"),
        cfg.get("category_id", "27"),
        **upload_kwargs,
    )
    when = (
        f"scheduled public at {ist_label(publish_at)}"
        if publish_at
        else f"privacy: {cfg.get('privacy', 'public')}"
    )
    summary(f"Uploaded '{title}': https://youtu.be/{vid} ({when})")
    st["videos"].append(
        {
            "title": title,
            "id": vid,
            "by": "yt-agent",
            "publish_at": publish_at,
            "date": datetime.datetime.utcnow().strftime("%Y-%m-%d"),
        }
    )
    if selected_topic:
        st.setdefault("used_topics", []).append(selected_topic)
    state.save(st)


def main():
    cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    code = os.environ.get("VIDEO_LANGUAGE") or cfg.get("language", "en")
    name, default_voice = LANGS.get(code, (code, cfg.get("voice", "en-US-BrianMultilingualNeural")))
    cfg["language"] = name
    lang_voices = cfg.get("cartoon_voices") or {}
    cfg["voice"] = lang_voices.get(code) or cfg.get("voice") or default_voice

    char_env = os.environ.get("CHARACTER", "").lower()
    if char_env in ("true", "1", "yes"):
        cfg.setdefault("character", {})["enabled"] = True
    elif char_env in ("false", "0", "no"):
        cfg.setdefault("character", {})["enabled"] = False

    style = os.environ.get("CARTOON_STYLE", "")
    cfg["cartoon_style"] = "" if style.startswith("None") else style
    dry = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")
    force = os.environ.get("FORCE_RUN", "").lower() in ("1", "true", "yes")
    st = state.load()

    per_run = int(cfg.get("videos_per_run", 1))

    mode, slot = next_free_slot(cfg, st)
    if mode == "full" and not dry and not force:
        summary("All publish slots in the next 36 hours are taken. Nothing to do.")
        sys.exit(0)
    if mode == "slot":
        print(f"Next free publish slot: {ist_label(slot)}", flush=True)

    failures = 0
    for _ in range(per_run):
        try:
            make_one(cfg, st, dry)
        except Exception as e:
            failures += 1
            print(f"ERROR: {e!r}", file=sys.stderr)
            traceback.print_exc()
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
