"""Video clip generator powered by Gemini Omni 1.2 Flash with hard wall-clock timeouts."""
import base64
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import os
import pathlib
import time
import requests
from google import genai
from google.genai import types
from . import imagegen

_last_call = 0.0
_omni_unavailable = False


def _client():
    api_key = os.environ["GEMINI_API_KEY"]
    try:
        opts = types.HttpOptions(
            api_version="v1beta",
            timeout=45_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
    except Exception:
        opts = {"api_version": "v1beta", "timeout": 45_000}
    return genai.Client(api_key=api_key, http_options=opts)


def _download_uri(uri: str, dest: str):
    api_key = os.environ["GEMINI_API_KEY"]
    r = requests.get(uri, headers={"x-goog-api-key": api_key}, timeout=45)
    r.raise_for_status()
    pathlib.Path(dest).write_bytes(r.content)


def _save_video_obj(vid_obj, dest: str) -> str | None:
    if vid_obj is None:
        return None
    data = vid_obj.get("data") if isinstance(vid_obj, dict) else getattr(vid_obj, "data", None)
    if data:
        raw = base64.b64decode(data) if isinstance(data, str) else data
        pathlib.Path(dest).write_bytes(raw)
        return str(dest)
    uri = vid_obj.get("uri") if isinstance(vid_obj, dict) else getattr(vid_obj, "uri", None)
    if uri:
        _download_uri(uri, dest)
        return str(dest)
    return None


def _find_video_in_interaction(cur, dest: str) -> str | None:
    outputs = cur.get("outputs") if isinstance(cur, dict) else getattr(cur, "outputs", None)
    for out in outputs or []:
        otype = (out.get("type") if isinstance(out, dict) else getattr(out, "type", "")) or ""
        if str(otype).lower() == "video":
            saved = _save_video_obj(out, dest)
            if saved:
                return saved
        nested_vid = out.get("video") if isinstance(out, dict) else getattr(out, "video", None)
        saved = _save_video_obj(nested_vid, dest)
        if saved:
            return saved

    out_vid = cur.get("output_video") if isinstance(cur, dict) else getattr(cur, "output_video", None)
    return _save_video_obj(out_vid, dest)


def _call_omni_once(model: str, full_prompt: str, aspect_ratio: str, resolution: str, clip_sec: int, dest_mp4: str) -> str:
    client = _client()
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

    deadline = time.time() + 45
    cur = interaction
    while time.time() < deadline:
        saved = _find_video_in_interaction(cur, dest_mp4)
        if saved:
            return saved

        status = str(
            (cur.get("status") if isinstance(cur, dict) else getattr(cur, "status", "")) or ""
        ).lower()
        if status in ("completed", "succeeded", "done"):
            raise RuntimeError("Omni completed without video bytes")
        if status in ("failed", "cancelled", "error"):
            raise RuntimeError(f"Omni failed with status={status}")

        inter_id = cur.get("id") if isinstance(cur, dict) else getattr(cur, "id", None)
        if not inter_id:
            raise RuntimeError("Omni response missing interaction id")
        time.sleep(3)
        cur = client.interactions.get(id=inter_id)

    raise TimeoutError("Timed out polling Gemini Omni interaction")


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
    """Generate a 9:16 MP4 clip via Gemini Omni, or fall back immediately to Gemini/Pillow images."""
    global _last_call, _omni_unavailable
    vtype = (visual_type or "illustration").strip().lower()

    if vtype == "quote" and quote_text:
        jpg_dest = str(pathlib.Path(dest_mp4).with_suffix(".jpg"))
        return imagegen.render_quote_card(
            quote_text, quote_author, jpg_dest, seed, width=width, height=height
        )

    if not _omni_unavailable:
        active_style = (nature_style or style) if vtype == "nature" else style
        clip_sec = max(3, min(15, int(round(duration_sec))))
        full_prompt = (
            f"{prompt}. {active_style}. "
            "Single continuous smooth shot, no scene cuts, no dialogue, no narration, "
            "no speech, no text overlays, no captions, no watermarks."
        )

        wait = delay - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()

        # Hard 50s wall-clock guard prevents google-genai Retry-After sleeps from hanging CI
        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(
            _call_omni_once, model, full_prompt, aspect_ratio, resolution, clip_sec, dest_mp4
        )
        try:
            res = fut.result(timeout=50)
            pool.shutdown(wait=False)
            return res
        except FutureTimeout:
            pool.shutdown(wait=False)
            _omni_unavailable = True
            print(
                "WARN: Gemini Omni timed out or hit Retry-After sleep (>50s); switching run to image mode.",
                flush=True,
            )
        except Exception as e:
            pool.shutdown(wait=False)
            _omni_unavailable = True
            print(
                f"WARN: Gemini Omni unavailable ({str(e)[:180]}); switching run to image mode.",
                flush=True,
            )

    if fallback_to_image:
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

    raise RuntimeError("Gemini Omni clip generation failed and fallback_to_image is disabled.")
