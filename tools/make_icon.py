"""Build the app icons from the LowKey logo.

    assets/lowkey logo.png  (source artwork, large, with soft glow)
      -> assets/icon.png    256x256, cropped tight - used for the tray icon
      -> assets/icon.ico    16..256 px - embedded in LowKey.exe
"""
import os

from PIL import Image, ImageEnhance

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "assets", "lowkey logo.png")
OUT_PNG = os.path.join(ROOT, "assets", "icon.png")
OUT_ICO = os.path.join(ROOT, "assets", "icon.ico")

# Pixels fainter than this are outer glow / speckle; they turn to mush at tray
# sizes, so the crop box ignores them.
ALPHA_CUTOFF = 60


def square_logo(size: int) -> Image.Image:
    src = Image.open(SRC).convert("RGBA")
    mask = src.getchannel("A").point(lambda a: 255 if a > ALPHA_CUTOFF else 0)
    src = src.crop(mask.getbbox())
    side = max(src.size)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(src, ((side - src.width) // 2, (side - src.height) // 2))
    return canvas.resize((size, size), Image.LANCZOS)


def crisp(img: Image.Image) -> Image.Image:
    """Firm up the soft glow so small sizes stay readable (same as the tray)."""
    img = ImageEnhance.Color(img).enhance(1.4)
    img.putalpha(img.getchannel("A").point(lambda a: min(255, int(a * 1.7))))
    return img


def main() -> None:
    big = square_logo(256)
    big.save(OUT_PNG, optimize=True)
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    frames = [crisp(square_logo(s)) if s <= 48 else square_logo(s) for s in sizes]
    frames[-1].save(OUT_ICO, format="ICO", sizes=[(s, s) for s in sizes],
                    append_images=frames[:-1])
    print("wrote", OUT_PNG)
    print("wrote", OUT_ICO)


if __name__ == "__main__":
    main()
