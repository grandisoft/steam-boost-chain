"""Generate app icon (PNG + multi-size ICO) for Steam Boost Chain.

Style follows the reference project: dark navy rounded square, blue chain
links, green forward arrow — suggesting a chained proxy route.
"""
from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
ASSETS.mkdir(exist_ok=True)

BG = (28, 45, 66, 255)        # dark navy
BG_EDGE = (58, 96, 140, 255)  # blue border
BLUE = (91, 165, 233, 255)    # link blue
GREEN = (126, 196, 94, 255)   # arrow green
WHITE = (235, 244, 255, 255)


def draw_logo(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    m = int(size * 0.045)
    radius = int(size * 0.22)
    # rounded square with blue-ish border
    d.rounded_rectangle([m, m, size - m, size - m], radius=radius, fill=BG_EDGE)
    m2 = int(size * 0.075)
    d.rounded_rectangle([m2, m2, size - m2, size - m2], radius=int(radius * 0.85), fill=BG)

    # two interlocking rounded-rectangle chain links (blue)
    link_w = int(size * 0.30)
    link_h = int(size * 0.17)
    thick = max(2, int(size * 0.055))
    cy1 = int(size * 0.36)
    cy2 = int(size * 0.53)
    cx1 = int(size * 0.40)
    cx2 = int(size * 0.61)
    for cx, cy in ((cx1, cy1), (cx2, cy2)):
        d.rounded_rectangle(
            [cx - link_w // 2, cy - link_h // 2, cx + link_w // 2, cy + link_h // 2],
            radius=link_h // 2, outline=BLUE, width=thick,
        )
    # small connector between links
    d.line([cx1 + link_w // 3, cy1 + link_h // 4, cx2 - link_w // 3, cy2 - link_h // 4],
           fill=BLUE, width=thick)

    # green arrow pointing right-down (forward)
    ax = size * 0.50
    ay = size * 0.60
    aw = size * 0.30
    ah = size * 0.17
    pts = [
        (ax - aw * 0.30, ay - ah * 0.45),
        (ax + aw * 0.20, ay - ah * 0.45),
        (ax + aw * 0.20, ay - ah * 0.85),
        (ax + aw * 0.52, ay),
        (ax + aw * 0.20, ay + ah * 0.85),
        (ax + aw * 0.20, ay + ah * 0.45),
        (ax - aw * 0.30, ay + ah * 0.45),
    ]
    d.polygon(pts, fill=GREEN)
    return img


def main() -> None:
    png = draw_logo(256)
    png.save(ASSETS / "icon.png")

    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [draw_logo(s) for s in sizes]

    # Build the ICO container manually — Pillow's ICO save path only writes
    # the first image when append_images is used with mixed sizes.
    import io
    import struct

    # Reserve space for header + directory entries first, so data offsets
    # are absolute positions within the final file.
    header_size = 6 + 16 * len(sizes)
    directory = bytearray()
    payload = bytearray()
    for s, frame in zip(sizes, frames):
        b = io.BytesIO()
        frame.save(b, format="PNG")
        data = b.getvalue()
        directory += struct.pack(
            "<BBBBHHII",
            s if s < 256 else 0, s if s < 256 else 0,
            0, 0, 1, 32, len(data), header_size + len(payload),
        )
        payload += data
    ico = struct.pack("<HHH", 0, 1, len(sizes)) + bytes(directory) + bytes(payload)
    (ASSETS / "icon.ico").write_bytes(ico)
    print("icons written:", ASSETS / "icon.png", ASSETS / "icon.ico")


if __name__ == "__main__":
    main()
