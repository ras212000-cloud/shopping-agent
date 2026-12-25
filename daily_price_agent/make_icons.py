"""Generate the PWA icons for the shopping cart builder (run once; outputs are committed).

Usage:
  python make_icons.py

Writes into pwa/icons/:
  icon-192.png, icon-512.png, icon-maskable-512.png, apple-touch-icon.png, favicon.ico
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BASE = Path(__file__).resolve().parent
OUT = BASE / "pwa" / "icons"

# Design colours
GREEN_TOP = (18, 184, 134)     # #12b886
GREEN_BOTTOM = (6, 112, 90)    # #06705a
INK_GREEN = (6, 110, 88)
WHITE = (255, 255, 255, 255)

S = 2048  # supersampled canvas (downscaled to 1024, then exported)


def _font(size: int) -> ImageFont.FreeTypeFont:
    for name in ("arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


def _gradient(size: int) -> Image.Image:
    img = Image.new("RGB", (size, size), GREEN_BOTTOM)
    px = img.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * (size - 1))
            px[x, y] = tuple(int(GREEN_TOP[i] * (1 - t) + GREEN_BOTTOM[i] * t) for i in range(3))
    # soft highlight in the top-left
    hl = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(hl)
    d.ellipse([-size * 0.35, -size * 0.45, size * 0.75, size * 0.55], fill=42)
    white = Image.new("RGB", (size, size), (255, 255, 255))
    img = Image.composite(white, img, hl.point(lambda v: int(v * 0.5)))
    return img.convert("RGBA")


def _draw_glyph(img: Image.Image, scale: float = 1.0) -> Image.Image:
    """Draw a white shopping cart with a rupee mark inside a centred safe zone."""
    d = ImageDraw.Draw(img)
    cx = cy = img.width / 2

    def P(x: float, y: float) -> tuple[int, int]:
        """Map design coordinates (0..1024 space) -> canvas pixels, scaled about the centre."""
        return (int(cx + (x - 512) * scale * (img.width / 1024)),
                int(cy + (y - 512) * scale * (img.width / 1024)))

    def W(v: float) -> int:
        return max(1, int(v * scale * (img.width / 1024)))

    # --- handle: rounded polyline from top-left into the basket's left rail ---
    handle = [(204, 268), (296, 268), (368, 470)]
    pts = [P(*p) for p in handle]
    d.line(pts, fill=WHITE, width=W(46), joint="curve")
    for p in pts:
        r = W(23)
        d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=WHITE)

    # --- basket: trapezoid with thick rounded strokes ---
    tl, tr, br, bl = (318, 356), (806, 356), (742, 660), (382, 660)
    poly = [P(*q) for q in (tl, tr, br, bl)]
    d.polygon(poly, fill=WHITE)
    # round the corners
    for q in poly:
        r = W(34)
        d.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=WHITE)

    # --- rupee mark inside the basket (green) ---
    try:
        f = _font(W(196))
        text = "\u20b9"
        bbox = d.textbbox((0, 0), text, font=f)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = int(cx - tw / 2 - bbox[0])
        ty = int(P(0, 470)[1] - th / 2 - bbox[1])
        d.text((tx, ty), text, font=f, fill=INK_GREEN + (255,))
    except Exception:
        pass

    # --- wheels ---
    for x in (446, 690):
        cxw, cyw = P(x, 760)
        r = W(46)
        d.ellipse([cxw - r, cyw - r, cxw + r, cyw + r], fill=WHITE)
        ri = W(17)
        d.ellipse([cxw - ri, cyw - ri, cxw + ri, cyw + ri], fill=INK_GREEN + (255,))
    return img


def render(size: int, maskable: bool = False) -> Image.Image:
    base = _gradient(S)
    base = _draw_glyph(base, scale=0.76 if maskable else 1.0)
    return base.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    icon512 = render(1024)
    icon512.resize((512, 512), Image.LANCZOS).save(OUT / "icon-512.png")
    icon512.resize((192, 192), Image.LANCZOS).save(OUT / "icon-192.png")
    render(1024, maskable=True).resize((512, 512), Image.LANCZOS).save(OUT / "icon-maskable-512.png")
    icon512.resize((180, 180), Image.LANCZOS).save(OUT / "apple-touch-icon.png")
    # favicon.ico (multi-size)
    icon512.resize((256, 256), Image.LANCZOS).save(
        OUT / "favicon.ico", format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)]
    )
    for f in sorted(OUT.iterdir()):
        print(f"wrote {f.name} ({f.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
