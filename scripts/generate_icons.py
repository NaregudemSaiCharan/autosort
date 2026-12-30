#!/usr/bin/env python3
"""Generate crisp cross-platform AutoSort app icons (PNG, ICO, ICNS)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = ROOT / "assets"


def draw_icon(size: int = 512) -> Image.Image:
    """Draw a clean, anti-aliased rounded-square folder-organizer icon."""
    hi = size * 4
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Background rounded gradient (approximated via horizontal bands inside a mask).
    mask = Image.new("L", (hi, hi), 0)
    mask_draw = ImageDraw.Draw(mask)
    pad = int(hi * 0.04)
    radius = int(hi * 0.22)
    mask_draw.rounded_rectangle((pad, pad, hi - pad, hi - pad), radius=radius, fill=255)

    bg = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    bg_draw = ImageDraw.Draw(bg)
    for y in range(hi):
        t = y / max(1, hi - 1)
        r = int(37 * (1 - t) + 15 * t)
        g = int(99 * (1 - t) + 118 * t)
        b = int(235 * (1 - t) + 110 * t)
        bg_draw.line([(0, y), (hi, y)], fill=(r, g, b, 255))
    img.paste(bg, (0, 0), mask)

    # Back folder tab + body
    fx0, fy0 = int(hi * 0.17), int(hi * 0.26)
    fx1, fy1 = int(hi * 0.83), int(hi * 0.77)
    tab_x1 = int(hi * 0.45)
    tab_y0 = int(hi * 0.19)
    draw.rounded_rectangle((fx0, tab_y0, tab_x1, fy0 + int(hi * 0.12)), radius=int(hi * 0.045), fill=(255, 255, 255, 225))
    draw.rounded_rectangle((fx0, fy0, fx1, fy1), radius=int(hi * 0.06), fill=(255, 255, 255, 248))

    # Colored category bars inside folder representing sorted subfolders
    bar_colors = [
        (59, 130, 246, 255),   # blue (Documents)
        (16, 185, 129, 255),   # emerald (Images)
        (245, 158, 11, 255),   # amber (Archives)
    ]
    bar_y_start = int(hi * 0.36)
    bar_h = int(hi * 0.075)
    bar_gap = int(hi * 0.042)
    bar_x0 = int(hi * 0.25)
    bar_widths = [0.50, 0.38, 0.30]

    for idx, (color, width_frac) in enumerate(zip(bar_colors, bar_widths)):
        y0 = bar_y_start + idx * (bar_h + bar_gap)
        x1 = bar_x0 + int(hi * width_frac)
        draw.rounded_rectangle((bar_x0, y0, x1, y0 + bar_h), radius=bar_h // 2, fill=color)

    # Crisp sorting badge checkmark in bottom-right corner
    cx, cy = int(hi * 0.72), int(hi * 0.69)
    br = int(hi * 0.13)
    draw.ellipse((cx - br, cy - br, cx + br, cy + br), fill=(15, 23, 42, 255), outline=(255, 255, 255, 255), width=max(4, int(hi * 0.018)))
    p1 = (cx - int(br * 0.42), cy + int(br * 0.02))
    p2 = (cx - int(br * 0.10), cy + int(br * 0.34))
    p3 = (cx + int(br * 0.46), cy - int(br * 0.30))
    draw.line([p1, p2, p3], fill=(52, 211, 153, 255), width=max(6, int(hi * 0.032)), joint="curve")

    return img.resize((size, size), resample=Image.Resampling.LANCZOS)


def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    master = draw_icon(512)

    png_path = ASSETS_DIR / "autosort.png"
    master.save(png_path, format="PNG")

    ico_path = ASSETS_DIR / "autosort.ico"
    master.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )

    icns_path = ASSETS_DIR / "autosort.icns"
    try:
        master.save(icns_path, format="ICNS")
    except Exception as exc:
        print(f"Warning: could not write ICNS ({exc}); macOS build can convert PNG via iconutil.")

    print(f"Generated icons in {ASSETS_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
