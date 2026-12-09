"""suits.py — vector-drawn suit glyphs shared by simulator and vision.

The device's only font (Pillow's embedded Aerial) renders all four suit
unicode chars as the same blob, so both renderer and recognizer must use
vector art instead. These routines draw crisp suit shapes into PIL images
with primitives only. Vision templates are rendered with the very same
code, so sim accuracy is exact; on real clients the shapes are close
enough for template matching because suit art is near-universal.

Shape definitions are normalized to a 0..1 coordinate box and scaled.
"""
from __future__ import annotations

from typing import Tuple

from PIL import Image, ImageDraw

SUITS = "shdc"
SUIT_GLYPH = {"s": "\u2660", "h": "\u2665", "d": "\u2666", "c": "\u2663"}


def _pts(shape: str, w: int, h: int):
    """Polygon/ellipse control points for each suit in pixel space."""
    cx, cy = w / 2.0, h / 2.0
    if shape == "d":  # diamond
        return [(cx, 0), (w * 0.86, cy), (cx, h), (w * 0.14, cy)]
    return None


def draw_suit(im: Image.Image, suit: str, box: Tuple[int, int, int, int], color) -> None:
    """Draw suit glyph inside pixel box (x,y,w,h) of image `im`.

    All four suits use circles/polygons/arcs sized relative to the box so
    they scale cleanly to any card size.
    """
    x, y, w, h = box
    d = ImageDraw.Draw(im)
    cx = x + w / 2.0
    if suit == "d":
        pts = [(cx, y), (x + w * 0.88, y + h / 2), (cx, y + h), (x + w * 0.12, y + h / 2)]
        d.polygon(pts, fill=color)
    elif suit == "h":
        r = w * 0.30
        # two lobes
        d.ellipse([cx - r * 2, y + h * 0.06, cx, y + h * 0.06 + r * 2], fill=color)
        d.ellipse([cx, y + h * 0.06, cx + r * 2, y + h * 0.06 + r * 2], fill=color)
        # bottom point
        pts = [(cx - r * 1.85, y + h * 0.38), (cx + r * 1.85, y + h * 0.38), (cx, y + h)]
        d.polygon(pts, fill=color)
    elif suit == "s":
        r = w * 0.30
        # inverted heart-ish top: two lobes near bottom of upper half + apex
        pts = [(cx, y), (cx - w * 0.46, y + h * 0.62), (cx + w * 0.46, y + h * 0.62)]
        d.polygon(pts, fill=color)
        d.ellipse([cx - r * 2, y + h * 0.28, cx, y + h * 0.28 + r * 2], fill=color)
        d.ellipse([cx, y + h * 0.28, cx + r * 2, y + h * 0.28 + r * 2], fill=color)
        # stem
        d.rectangle([cx - w * 0.07, y + h * 0.55, cx + w * 0.07, y + h * 0.88], fill=color)
        d.polygon([(cx - w * 0.22, y + h), (cx + w * 0.22, y + h), (cx, y + h * 0.8)], fill=color)
    elif suit == "c":
        r = w * 0.30
        # three circles
        d.ellipse([cx - r, y, cx + r, y + r * 2], fill=color)
        d.ellipse([cx - r * 2, y + h * 0.34, cx, y + h * 0.34 + r * 2], fill=color)
        d.ellipse([cx, y + h * 0.34, cx + r * 2, y + h * 0.34 + r * 2], fill=color)
        # stem
        d.rectangle([cx - w * 0.07, y + h * 0.5, cx + w * 0.07, y + h * 0.88], fill=color)
        d.polygon([(cx - w * 0.22, y + h), (cx + w * 0.22, y + h), (cx, y + h * 0.8)], fill=color)


def render_template(suit: str, size: int = 28) -> Image.Image:
    """Render a suit glyph as white-on-black L-mode template image."""
    im = Image.new("L", (size, size), 0)
    draw_suit(im, suit, (1, 1, size - 2, size - 2), 255)
    return im


if __name__ == "__main__":
    for s in SUITS:
        render_template(s).save("/tmp/suit_%s.png" % s)
    print("suit templates in /tmp")
