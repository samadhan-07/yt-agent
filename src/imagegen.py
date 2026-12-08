"""Dynamic HD visual generator supporting:
1. 'illustration' / 'nature': Native Gemini 2K/HD Image generation + Pexels originals + clean fallback
2. 'quote': Local editorial typographic quote card rendered with Pillow
"""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import io
import os
import textwrap
import time
import requests
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFont
from google import genai
from google.genai import types

_last_call = 0.0
_gemini_image_unavailable = False

# Prioritize 2K-capable Gemini image models first for maximum clarity
GEMINI_IMAGE_MODELS = [
    "gemini-3.1-flash-image-preview",
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-lite-image",
]

QUOTE_PALETTES = [
    ((18, 24, 34), (34, 46, 62), (222, 174, 104)),    # Deep Slate & Warm Ochre
    ((22, 20, 28), (44, 38, 52), (214, 168, 124)),    # Charcoal Plum & Amber
    ((16, 28, 28), (30, 52, 50), (206, 182, 132)),    # Midnight Pine & Sand
]


def _load_font(size: int, italic: bool = False):
    lang = os.environ.get("VIDEO_LANGUAGE", "en").lower()
    if lang in ("hi", "hindi"):
        candidates = [
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Bold.otf",
            "/usr/share/fonts/truetype/noto/NotoSerifDevanagari-Regular.ttf",
        ]
    elif italic:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf",
            "georgiai.ttf",
        ]
    else:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
            "georgia.ttf",
        ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _polish_hd(img: Image.Image, sharpness: float = 1.12, contrast: float = 1.03) -> Image.Image:
    """Apply subtle micro-contrast and edge clarity without introducing artifacts."""
    img = ImageEnhance.Contrast(img).enhance(contrast)
    img = ImageEnhance.Sharpness(img).enhance(sharpness)
    return img


def render_quote_card(
    quote_text: str, author: str, dest: str, seed: int, width: int = 1080, height: int = 1920
) -> str:
    """Render a crisp, ultra-clean typographic quote card."""
    c_outer, c_inner, accent = QUOTE_PALETTES[seed % len(QUOTE_PALETTES)]
    is_vertical = height > width

    y = np.linspace(-1.0, 1.0, height)[:, None]
    x = np.linspace(-1.0, 1.0, width)[None, :]
    dist = np.clip(np.sqrt(x * x + y * y) / 1.35, 0.0, 1.0)

    bg = np.zeros((height, width, 3), dtype=np.float32)
    for ch in range(3):
        bg[:, :, ch] = c_inner[ch] * (1.0 - dist) + c_outer[ch] * dist

    # Minimal dithering (1.5) to prevent gradient banding while keeping the background clean
    np_rng = np.random.default_rng(seed)
    dither = np_rng.normal(0.0, 1.5, size=(height, width, 1))
    bg = np.clip(bg + dither, 0, 255).astype(np.uint8)

    img = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(img)

    pad_x = 72
    pad_top = 180 if is_vertical else 68
    pad_bottom = 380 if is_vertical else 68
    border_col = tuple(min(255, int(c * 1.45)) for c in c_inner)
    draw.rectangle([pad_x, pad_top, width - pad_x, height - pad_bottom], outline=border_col, width=2)

    q_font = _load_font(52 if is_vertical else 54, italic=False)
    a_font = _load_font(32 if is_vertical else 30, italic=True)

    raw_quote = quote_text.strip().strip('"“”')
    cleaned = f"“{raw_quote}”"
    wrap_cols = 24 if is_vertical else 38
    wrapped_lines = textwrap.wrap(cleaned, width=wrap_cols)

    line_heights = []
    for line in wrapped_lines:
        bbox = draw.textbbox((0, 0), line, font=q_font)
        line_heights.append((bbox[3] - bbox[1]) + 24)

    total_text_h = sum(line_heights)
    author_gap = 48 if author else 0
    block_h = total_text_h + author_gap + (40 if author else 0)
    safe_center_y = (pad_top + (height - pad_bottom)) // 2 if is_vertical else (height // 2)
    cur_y = safe_center_y - (block_h // 2)

    rule_w = 110
    draw.line(
        [(width - rule_w) // 2, cur_y - 42, (width + rule_w) // 2, cur_y - 42],
        fill=accent,
        width=3,
    )

    for line, lh in zip(wrapped_lines, line_heights):
        bbox = draw.textbbox((0, 0), line, font=q_font)
        lw = bbox[2] - bbox[0]
        draw.text(((width - lw) // 2, cur_y), line, font=q_font, fill=(244, 240, 232))
        cur_y += lh

    if author:
        cur_y += 22
        attr = f"— {author.lstrip('—- ')}"
        bbox = draw.textbbox((0, 0), attr, font=a_font)
        aw = bbox[2] - bbox[0]
        draw.text(((width - aw) // 2, cur_y), attr, font=a_font, fill=accent)

    img.save(dest, format="JPEG", quality=98, subsampling=0)
    return str(dest)


def _render_procedural_art(dest: str, seed: int, width: int, height: int) -> str:
    """Clean, grain-free minimalist landscape fallback."""
    c_outer, c_inner, accent = QUOTE_PALETTES[seed % len(QUOTE_PALETTES)]
    rng = np.random.default_rng(seed)

    y = np.linspace(0.0, 1.0, height)[:, None]
    x = np.linspace(-1.0, 1.0, width)[None, :]
    glow = np.exp(-((x * 1.4) ** 2 + ((y - 0.38) * 2.6) ** 2))

    bg = np.zeros((height, width, 3), dtype=np.float32)
    for ch in range(3):
        base_grad = c_outer[ch] * (1.0 - y * 0.55) + c_inner[ch] * (y * 0.55)
        bg[:, :, ch] = base_grad + (accent[ch] - base_grad) * (0.42 * glow)

    dither = rng.normal(0.0, 1.5, size=(height, width, 1))
    bg = np.clip(bg + dither, 0, 255).astype(np.uint8)
    img = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    cx = int(width * (0.38 + 0.24 * ((seed % 5) / 4.0)))
    cy = int(height * 0.36)
    r = int(min(width, height) * 0.13)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*accent, 210))

    horizon_y = int(height * 0.64)
    draw.rectangle([0, horizon_y, width, height], fill=(*c_outer, 245))
    draw.line([(0, horizon_y), (width, horizon_y)], fill=(*accent, 140), width=3)

    img.convert("RGB").save(dest, format="JPEG", quality=98, subsampling=0)
    return str(dest)


def _try_pexels_nature(query: str, dest: str, seed: int, width: int, height: int) -> str | None:
    """Optional real HD nature photo via Pexels if PEXELS_API_KEY is configured."""
    pexels_key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not pexels_key:
        return None
    orientation = "portrait" if height > width else "landscape"
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": pexels_key},
            params={"query": query, "orientation": orientation, "per_page": 10},
            timeout=25,
        )
        r.raise_for_status()
        photos = r.json().get("photos") or []
        if not photos:
            return None
        chosen = photos[seed % len(photos)]
        # Download full uncompressed original first for maximum HD sharpness
        src_url = chosen["src"].get("original") or chosen["src"].get("large2x")
        img_resp = requests.get(src_url, timeout=45)
        img_resp.raise_for_status()
        img = Image.open(io.BytesIO(img_resp.content)).convert("RGB")

        target_ratio = width / height
        src_w, src_h = img.size
        src_ratio = src_w / src_h
        if src_ratio > target_ratio:
            new_w = int(src_h * target_ratio)
            left = (src_w - new_w) // 2
            img = img.crop((left, 0, left + new_w, src_h))
        else:
            new_h = int(src_w / target_ratio)
            top = (src_h - new_h) // 2
            img = img.crop((0, top, src_w, top + new_h))
        img = img.resize((width, height), Image.Resampling.LANCZOS)
        img = _polish_hd(img, sharpness=1.08, contrast=1.02)
        img.save(dest, format="JPEG", quality=98, subsampling=0)
        return str(dest)
    except Exception:
        return None


def _call_gemini_image(model_name: str, full_prompt: str, aspect_ratio: str, dest: str, width: int, height: int) -> str:
    api_key = os.environ["GEMINI_API_KEY"]
    try:
        opts = types.HttpOptions(
            timeout=45_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
    except Exception:
        opts = {"timeout": 45_000}
    client = genai.Client(api_key=api_key, http_options=opts)

    # Request 2K HD resolution first; fall back to default size if model only supports 1K
    try:
        resp = client.models.generate_content(
            model=model_name,
            contents=[full_prompt],
            config=types.GenerateContentConfig(
                response_modalities=["IMAGE"],
                image_config=types.ImageConfig(aspect_ratio=aspect_ratio, image_size="2K"),
            ),
        )
    except Exception as e:
        if "image_size" in str(e) or "400" in str(e):
            resp = client.models.generate_content(
                model=model_name,
                contents=[full_prompt],
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio=aspect_ratio),
                ),
            )
        else:
            raise

    parts = list(getattr(resp, "parts", None) or [])
    if not parts and getattr(resp, "candidates", None):
        parts = list(resp.candidates[0].content.parts or [])

    for part in parts:
        inline = getattr(part, "inline_data", None)
        raw = getattr(inline, "data", None) if inline else None
        if raw:
            img = Image.open(io.BytesIO(raw)).convert("RGB")
            if img.size != (width, height):
                img = img.resize((width, height), Image.Resampling.LANCZOS)
            img = _polish_hd(img, sharpness=1.12, contrast=1.03)
            img.save(dest, format="JPEG", quality=98, subsampling=0)
            return str(dest)

    raise RuntimeError(f"{model_name} returned no image bytes")


def generate(
    prompt,
    style,
    dest,
    seed,
    model="flux",
    delay=16,
    width=1080,
    height=1920,
    visual_type="illustration",
    quote_text="",
    quote_author="",
    nature_style="",
):
    global _last_call, _gemini_image_unavailable
    vtype = (visual_type or "illustration").strip().lower()

    if vtype == "quote" and quote_text:
        return render_quote_card(quote_text, quote_author, dest, seed, width=width, height=height)

    if vtype == "nature":
        pexels_hit = _try_pexels_nature(prompt, dest, seed, width, height)
        if pexels_hit:
            return pexels_hit
        active_style = nature_style or style
    else:
        active_style = style

    aspect_ratio = "9:16" if height > width else "16:9"
    full = (
        f"{prompt}. {active_style}. "
        "Ultra-sharp focus, crystal clear 4K HD resolution, clean smooth details, no blur, no noise, no grain, no text, no watermarks."
    )

    if not _gemini_image_unavailable and os.environ.get("GEMINI_API_KEY"):
        wait = 2.0 - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()

        for g_model in GEMINI_IMAGE_MODELS:
            pool = ThreadPoolExecutor(max_workers=1)
            fut = pool.submit(_call_gemini_image, g_model, full, aspect_ratio, dest, width, height)
            try:
                res = fut.result(timeout=50)
                pool.shutdown(wait=False)
                return res
            except FutureTimeout:
                pool.shutdown(wait=False)
                print(f"WARN: {g_model} timed out (>50s)", flush=True)
            except Exception as e:
                pool.shutdown(wait=False)
                err_str = str(e)
                print(f"WARN: {g_model} failed ({err_str[:160]})", flush=True)
                if any(code in err_str for code in ("403", "PERMISSION_DENIED")):
                    _gemini_image_unavailable = True
                    break

    print("Using procedural atmospheric visual fallback for this scene.", flush=True)
    return _render_procedural_art(dest, seed, width, height)


def make_thumbnail(bg_image_path: str, hook_text: str, dest: str) -> str:
    """Create a 1280x720 HD preview/cover image from Scene 1's artwork."""
    tw, th = 1280, 720
    base = Image.open(bg_image_path).convert("RGB").resize((tw, th), Image.Resampling.LANCZOS)
    base = ImageEnhance.Contrast(base).enhance(1.18)
    base = ImageEnhance.Color(base).enhance(1.15)
    base = ImageEnhance.Sharpness(base).enhance(1.12).convert("RGBA")

    grad = np.zeros((th, tw, 4), dtype=np.uint8)
    alpha_ramp = np.linspace(225, 15, tw, dtype=np.uint8)
    grad[:, :, 0] = 12
    grad[:, :, 1] = 16
    grad[:, :, 2] = 24
    grad[:, :, 3] = alpha_ramp[None, :]
    overlay = Image.fromarray(grad, mode="RGBA")

    composed = Image.alpha_composite(base, overlay).convert("RGB")
    draw = ImageDraw.Draw(composed)

    font = _load_font(64, italic=False)
    raw = hook_text.strip()
    display_text = raw.upper() if raw.isascii() else raw
    lines = textwrap.wrap(display_text, width=18)[:3]
    line_h = 84
    total_h = len(lines) * line_h
    start_y = (th - total_h) // 2

    draw.rectangle([60, start_y - 6, 68, start_y + total_h - 6], fill=(235, 180, 92))

    for idx, line in enumerate(lines):
        y = start_y + idx * line_h
        draw.text((92 + 3, y + 3), line, font=font, fill=(8, 10, 16))
        draw.text((92, y), line, font=font, fill=(248, 244, 236))

    composed.save(dest, format="JPEG", quality=98, subsampling=0, optimize=True)
    return str(dest)
