from __future__ import annotations

import io
from collections.abc import Iterable
from typing import Any

from PIL import Image, ImageDraw, ImageFont

GRID_COLOR = (255, 0, 80, 70)
GRID_LABEL_BG = (255, 255, 255, 200)
GRID_LABEL_FG = (200, 0, 60, 255)
KIND_COLORS = {
    "element": (0, 120, 255, 255),
    "frame": (220, 0, 200, 255),
    "box": (0, 170, 90, 255),
}
DEFAULT_MAX_WIDTH = 1600


def _font(size: int) -> Any:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1: fixed-size bitmap font
        return ImageFont.load_default()


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def annotate_screenshot(
    jpeg: bytes,
    *,
    css_width: float,
    css_height: float,
    boxes: Iterable[dict[str, Any]] | None = None,
    grid: int = 0,
    max_width: int = DEFAULT_MAX_WIDTH,
    quality: int = 80,
) -> tuple[bytes, dict[str, Any]]:
    img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    css_w = max(_num(css_width, img.width), 1.0)
    css_h = max(_num(css_height, img.height), 1.0)
    device_ratio = img.width / css_w
    out_w = min(round(css_w), max(int(max_width), 200))
    scale = out_w / css_w
    out_h = max(round(css_h * scale), 1)
    if (img.width, img.height) != (out_w, out_h):
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
        img = img.resize((out_w, out_h), resample)

    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    small = _font(11)
    label_font = _font(13)

    step = int(grid or 0)
    if step >= 10:
        x = step
        while x < css_w:
            px = round(x * scale)
            draw.line([(px, 0), (px, out_h)], fill=GRID_COLOR, width=1)
            draw.rectangle([px + 1, 0, px + 34, 12], fill=GRID_LABEL_BG)
            draw.text((px + 2, 0), str(int(x)), fill=GRID_LABEL_FG, font=small)
            x += step
        y = step
        while y < css_h:
            py = round(y * scale)
            draw.line([(0, py), (out_w, py)], fill=GRID_COLOR, width=1)
            draw.rectangle([0, py + 1, 33, py + 13], fill=GRID_LABEL_BG)
            draw.text((1, py + 1), str(int(y)), fill=GRID_LABEL_FG, font=small)
            y += step

    drawn: list[dict[str, Any]] = []
    for b in boxes or []:
        if not isinstance(b, dict):
            continue
        bx, by = _num(b.get("x")), _num(b.get("y"))
        bw, bh = _num(b.get("w")), _num(b.get("h"))
        if bw < 1 or bh < 1:
            continue
        if bx + bw <= 0 or by + bh <= 0 or bx >= css_w or by >= css_h:
            continue
        kind = str(b.get("kind") or "box")
        color = KIND_COLORS.get(kind, KIND_COLORS["box"])
        x0, y0 = round(bx * scale), round(by * scale)
        x1, y1 = round((bx + bw) * scale), round((by + bh) * scale)
        draw.rectangle([x0, y0, x1, y1], outline=color, width=2)
        label = str(b.get("label") or "").strip()
        if label:
            tw = int(draw.textlength(label, font=label_font)) + 6
            ly = y0 - 16 if y0 >= 16 else y0
            draw.rectangle([x0, ly, x0 + tw, ly + 15], fill=color)
            draw.text(
                (x0 + 3, ly + 1), label, fill=(255, 255, 255, 255), font=label_font
            )
        drawn.append(b)

    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=int(quality))
    meta = {
        "image_width": out_w,
        "image_height": out_h,
        "css_width": round(css_w),
        "css_height": round(css_h),
        "scale": round(scale, 4),
        "device_pixel_ratio": round(device_ratio, 3),
        "grid": step if step >= 10 else 0,
        "boxes_drawn": len(drawn),
    }
    return buf.getvalue(), meta
