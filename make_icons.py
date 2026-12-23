"""Generate PWA icons and optional QR code for phone login."""

from pathlib import Path
from PIL import Image, ImageDraw

OUT_DIR = Path(__file__).resolve().parent / "static"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def make_icon(size: int, dest: Path) -> None:
    img = Image.new("RGBA", (size, size), (12, 15, 20, 255))
    d = ImageDraw.Draw(img)
    pad = int(size * 0.14)
    d.rounded_rectangle([pad, pad, size - pad, size - pad], radius=int(size * 0.22), fill=(20, 25, 35, 255), outline=(56, 189, 248, 255), width=max(4, size // 28))
    # Minimal remote glyph: power/play dot + 4 directional dots
    cx, cy = size // 2, size // 2
    r_main = int(size * 0.10)
    d.ellipse([cx - r_main, cy - int(size * 0.18) - r_main, cx + r_main, cy - int(size * 0.18) + r_main], fill=(56, 189, 248, 255))
    r_sm = int(size * 0.055)
    off = int(size * 0.12)
    cy2 = cy + int(size * 0.13)
    for dx, dy in [(-off, 0), (off, 0), (0, -off), (0, off)]:
        d.ellipse([cx + dx - r_sm, cy2 + dy - r_sm, cx + dx + r_sm, cy2 + dy + r_sm], fill=(226, 232, 240, 255))
    img.save(dest, format="PNG")


if __name__ == "__main__":
    make_icon(192, OUT_DIR / "icon-192.png")
    make_icon(512, OUT_DIR / "icon-512.png")
    print("Icons generated.")
