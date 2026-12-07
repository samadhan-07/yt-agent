"""Video clip generator powered by Gemini Omni 1.2 Flash (gemini-omni-1.2-flash)."""
import base64
import os
import pathlib
import time
import requests
from google import genai
from . import imagegen

_last_call = 0.0


def _client():
    api_key = os.environ["GEMINI_API_KEY"]
    return genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})


def _download_uri(uri: str, dest: str):
    api_key = os.environ["GEMINI_API_KEY"]
    r = requests.get(uri, headers={"x-goog-api-key": api_key}, timeout=180)
    r.raise_for_status()
    pathlib.Path(dest).write_bytes(r.content)


def _extract_video(client, interaction, dest: str, timeout_sec: int = 240) -> str:
    deadline = time.time() + timeout_sec
    cur = interaction
    while time.time() < deadline:
        out_vid = getattr(cur, "output_video", None)
        if out_vid:
            data = getattr(out_vid, "data", None)
            if data:
                raw = base64.b64decode(data) if isinstance(data, str) else data
                pathlib.Path(dest).write_bytes(raw)
                return str(dest)
            uri = getattr(out_vid, "uri", None)
            if uri:
                _download_uri(uri, dest)
                return str(dest)

        status = str(getattr(cur, "status", "")).lower()
        if status in ("failed", "cancelled", "error"):
            raise RuntimeError(f"Omni interaction failed with status={status}: {cur}")

        time.sleep(4)
        cur = client.interactions.get(id=cur.id)

    raise TimeoutError(f"Timed out waiting for Gemini Omni video after {timeout_sec}s")


def generate_clip(
    prompt: str,
    style: str,
    dest_mp4: str,
    seed: int,
    duration_sec: float = 4.0,
    aspect_ratio: str = "9:16",
    resolution: str = "720p",
    model: str = "gemini-omni-1.2-flash",
    delay: float = 2.0,
    visual_type: str = "illustration",
    quote_text: str = "",
    quote_author: str = "",
    nature_style: str = "",
    fallback_to_image: bool = True,
    width: int = 1080,
    height: int = 1920,
    image_model: str = "flux",
    image_delay: int = 16,
) -> str:
    """Generate a 9:16 MP4 scene clip with Gemini Omni, or a JPG quote/fallback frame."""
    global _last_call
    vtype = (visual_type or "illustration").strip().lower()

    # Typographic quote cards render faster and sharper via Pillow
    if vtype == "quote" and quote_text:
        jpg_dest = str(pathlib.Path(dest_mp4).with_suffix(".jpg"))
        return imagegen.render_quote_card(
            quote_text, quote_author, jpg_dest, seed, width=width, height=height
        )

    active_style = (nature_style or style) if vtype == "nature" else style
    # Gemini Omni 1.2 Flash accepts whole-second durations from "3s" to "15s"
    clip_sec = max(3, min(15, int(round(duration_sec))))

    full_prompt = (
        f"{prompt}. {active_style}. "
        "Single continuous smooth shot, no scene cuts, no dialogue, no narration, "
        "no speech, no text overlays, no captions, no watermarks."
    )

    client = _client()
    last_err = None
    for attempt in range(3):
        wait = delay - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()
        try:
            interaction = client.interactions.create(
                model=model,
                input=full_prompt,
                response_format={
                    "type": "video",
                    "aspect_ratio": aspect_ratio,
                    "resolution": resolution,
                    "duration": f"{clip_sec}s",
                },
            )
            return _extract_video(client, interaction, dest_mp4)
        except Exception as e:
            last_err = e
            err_str = str(e)
            # Fail fast on non-retryable quota/auth errors so fallback triggers immediately
            if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str or "403" in err_str:
                break
            time.sleep(3 * (attempt + 1))

    if fallback_to_image:
        print(
            f"WARN: Gemini Omni unavailable ({last_err!r}); falling back to still image.",
            flush=True,
        )
        jpg_dest = str(pathlib.Path(dest_mp4).with_suffix(".jpg"))
        return imagegen.generate(
            prompt,
            style,
            jpg_dest,
            seed=seed,
            model=image_model,
            delay=image_delay,
            width=width,
            height=height,
            visual_type=vtype,
            quote_text=quote_text,
            quote_author=quote_author,
            nature_style=nature_style,
        )

    raise RuntimeError(f"Gemini Omni clip generation failed: {last_err}")
