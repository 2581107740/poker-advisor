"""vision.py — screenshot -> structured GameState.

Pure PIL implementation (no numpy/cv2 dependency):
  * card detection: white-fill test per card slot from layout.json
  * rank recognition: normalized template match over 13 rank glyph templates
  * suit recognition: template match over 4 suit glyphs + red/black color vote
  * numbers (pot/stack/call): projection segmentation + digit template match
  * action position: brightest seat-highlight scan point wins

Templates live in poker_advisor/templates/ — regenerate with
generate_templates() after font changes. See README tuning guide for
real-device calibration.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("vision")

# POKER_ADVISOR_TEMPLATE_DIR env var wins (Android: app-private files dir);
# otherwise templates live next to this module.
TEMPLATE_DIR = os.environ.get(
    "POKER_ADVISOR_TEMPLATE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates"))
LAYOUT_PATH = os.environ.get("POKER_ADVISOR_LAYOUT", os.path.join(os.path.dirname(os.path.abspath(__file__)), "layout.json"))

RANKS = "23456789TJQKA"
SUITS = "shdc"
SUIT_GLYPH = {"s": "\u2660", "h": "\u2665", "d": "\u2666", "c": "\u2663"}
DIGITS = "0123456789."
NORM = 24  # template normalization height


@dataclass
class GameState:
    """Structured poker state extracted from one screenshot."""
    hero_cards: List[int] = field(default_factory=list)
    board_cards: List[int] = field(default_factory=list)
    pot: float = 0.0
    bets: List[float] = field(default_factory=list)
    to_call: float = 0.0
    hero_stack: float = 0.0
    position: str = "MP"
    num_players: int = 2
    street: str = "preflop"
    facing_raise: bool = False
    confidence: float = 0.0
    raw: Dict = field(default_factory=dict)

    def to_dict(self) -> Dict:
        return {
            "hero_cards": self.hero_cards,
            "board_cards": self.board_cards,
            "pot": self.pot,
            "bets": self.bets,
            "to_call": self.to_call,
            "hero_stack": self.hero_stack,
            "position": self.position,
            "num_players": self.num_players,
            "street": self.street,
            "facing_raise": self.facing_raise,
            "confidence": round(self.confidence, 3),
        }


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def generate_templates(out_dir: str = TEMPLATE_DIR, size: int = 40) -> None:
    """Render rank/digit font glyphs and vector suit templates (white on black).

    Suit glyphs come from suits.py vector art because the device font renders
    all four suit characters identically; rank/digit glyphs use the font.
    """
    import suits as _suits
    os.makedirs(out_dir, exist_ok=True)
    f = _font(size)
    glyphs = [("rank_" + r, r) for r in RANKS]
    glyphs += [("digit_" + ("dot" if d == "." else d), d) for d in DIGITS]
    for name, ch in glyphs:
        probe = Image.new("L", (4, 4), 0)
        d = ImageDraw.Draw(probe)
        bb = d.textbbox((0, 0), ch, font=f)
        w, h = bb[2] - bb[0] + 4, bb[3] - bb[1] + 4
        im = Image.new("L", (max(w, 6), max(h, 6)), 0)
        d = ImageDraw.Draw(im)
        d.text((2 - bb[0], 2 - bb[1]), ch, font=f, fill=255)
        im.save(os.path.join(out_dir, name + ".png"))
    for s in SUITS:
        _suits.render_template(s, size=size).save(os.path.join(out_dir, "suitv_%s.png" % s))
    log.info("templates written to %s", out_dir)


class TemplateBank:
    """Loaded glyph templates, normalized to NORM px height, 0/1 bitmaps."""

    def __init__(self, directory: str = TEMPLATE_DIR) -> None:
        if not os.path.isdir(directory) or not any(f.startswith("suitv_") for f in os.listdir(directory)):
            generate_templates(directory)
        self.glyphs: Dict[str, List[List[int]]] = {}
        self.flat: Dict[str, Tuple[bytes, int, int]] = {}
        canonical = set("rank_" + r for r in RANKS)
        canonical |= set("digit_" + ("dot" if d == "." else d) for d in DIGITS)
        canonical |= set("suitv_" + s for s in SUITS)
        for fn in sorted(os.listdir(directory)):
            if not fn.endswith(".png"):
                continue
            name = fn[:-4]
            # alternate/reference samples (rank_7_hero_alt, suitv_d_alt, ...)
            # stay available as extra references but never enter match space
            if name not in canonical:
                continue
            im = Image.open(os.path.join(directory, fn)).convert("L")
            rows = self._norm(im)
            self.glyphs[fn[:-4]] = rows
            if rows and rows[0]:
                w, h = len(rows[0]), len(rows)
                self.flat[fn[:-4]] = (bytes(v for row in rows for v in row), w, h)
        if not self.glyphs:
            raise RuntimeError("no templates in " + directory)

    @staticmethod
    def _norm(im: Image.Image) -> List[List[int]]:
        """Crop to ink, scale to NORM height, return row-major 0/1 bitmap."""
        bbox = im.getbbox()
        if bbox:
            im = im.crop(bbox)
        w, h = im.size
        if h != NORM and h > 0:
            nw = max(1, round(w * NORM / h))
            im = im.resize((nw, NORM), Image.BILINEAR)
        w, h = im.size
        px = im.load()
        return [[1 if px[x, y] > 110 else 0 for x in range(w)] for y in range(h)]

    def match(self, bmp: List[List[int]], prefix: str) -> Tuple[str, float]:
        """Best-matching glyph name (prefix stripped) and similarity 0..1.

        Fast path: both probe and template are flattened row-major onto a
        shared-width canvas with zero padding, then compared in one zip
        pass. 24 rows x ~20 cols -> a few hundred byte pairs per glyph.
        """
        best_name, best_score = "", -1.0
        if not bmp or not bmp[0]:
            return best_name, 0.0
        for name, tpl in self.glyphs.items():
            if not name.startswith(prefix):
                continue
            score = _similarity(bmp, tpl)
            if score > best_score:
                best_name, best_score = name[len(prefix):], score
        return best_name, best_score


def _norm_width(bw: List[List[int]], tw: int = 24) -> List[List[int]]:
    """Nearest-neighbor rescale of a 0/1 bitmap to a fixed width.

    Glyphs of the same font scale proportionally, so two renderings of the
    same character share their aspect ratio; width-normalizing both probe
    and template to a common canvas makes the comparison shape-driven
    rather than aspect-driven (a narrow probe no longer scores free
    background agreement against narrow templates).
    """
    h = len(bw)
    w = len(bw[0]) if h else 0
    if w == 0 or w == tw:
        return bw
    out = []
    for y in range(h):
        row = []
        for x in range(tw):
            sx = min(w - 1, int(x * w / tw))
            row.append(bw[y][sx])
        out.append(row)
    return out


def _similarity(a: List[List[int]], b: List[List[int]]) -> float:
    """Pixel agreement of two 0/1 bitmaps on a width-normalized canvas."""
    ha, hb = len(a), len(b)
    if ha == 0 or hb == 0:
        return 0.0
    wa = len(a[0])
    wb = len(b[0])
    if wa != wb:
        # normalize widths before comparing (height already NORM for both)
        a = _norm_width(a)
        b = _norm_width(b)
    wa = len(a[0])
    wb = len(b[0])
    w = wa if wa > wb else wb
    if wa == wb:
        # fast path: same width, straight row zip without padding logic
        h = ha if ha < hb else hb
        agree = total = 0
        for y in range(h):
            ra, rb = a[y], b[y]
            for va, vb in zip(ra, rb):
                total += 1
                if va == vb:
                    agree += 1
        total += abs(ha - hb) * w
        return agree / total if total else 0.0
    # slow path: pad rows to common width once
    pa = [bytes(row) + b"\x00" * (w - len(row)) for row in a]
    pb = [bytes(row) + b"\x00" * (w - len(row)) for row in b]
    h = ha if ha < hb else hb
    agree = total = 0
    for y in range(h):
        for va, vb in zip(pa[y], pb[y]):
            total += 1
            if va == vb:
                agree += 1
    total += abs(ha - hb) * w
    return agree / total if total else 0.0


def _ink_bbox(bw: List[List[int]]) -> Optional[Tuple[int, int, int, int]]:
    h = len(bw)
    w = len(bw[0]) if h else 0
    minx, miny, maxx, maxy = w, h, -1, -1
    for y in range(h):
        row = bw[y]
        for x in range(w):
            if row[x]:
                if x < minx:
                    minx = x
                if x > maxx:
                    maxx = x
                if y < miny:
                    miny = y
                if y > maxy:
                    maxy = y
    if maxx < 0:
        return None
    return minx, miny, maxx + 1, maxy + 1


def _rescale(bw: List[List[int]], target_h: int) -> List[List[int]]:
    """Nearest-neighbor rescale of a 0/1 bitmap to target_h rows."""
    h = len(bw)
    w = len(bw[0]) if h else 0
    if h == 0 or w == 0:
        return bw
    nw = max(1, round(w * target_h / h))
    out = []
    for y in range(target_h):
        sy = min(h - 1, int(y * h / target_h))
        row = []
        for x in range(nw):
            sx = min(w - 1, int(x * w / nw))
            row.append(bw[sy][sx])
        out.append(row)
    return out


def to_bitmap(im: Image.Image, invert: bool = False) -> List[List[int]]:
    """Grayscale, binarize (ink=1), crop to ink, scale to NORM height.

    Fast path: PIL point() binarizes in C, getbbox() crops, resize() scales;
    python loops only touch the final 24-row bitmap. invert=True means
    bright glyphs on dark background.
    """
    g = im.convert("L")
    if invert:
        bwim = g.point(lambda v: 255 if v > 128 else 0)
    else:
        bwim = g.point(lambda v: 255 if v < 128 else 0)
    bbox = bwim.getbbox()
    if bbox is None:
        return []
    bwim = bwim.crop(bbox)
    w, h = bwim.size
    if h != NORM and h > 0:
        nw = max(1, round(w * NORM / h))
        bwim = bwim.resize((nw, NORM), Image.BILINEAR)
        # re-binarize after interpolation
        bwim = bwim.point(lambda v: 255 if v > 128 else 0)
    w, h = bwim.size
    px = bwim.load()
    return [[1 if px[x, y] > 128 else 0 for x in range(w)] for y in range(h)]


def _hdilate(bwim: Image.Image, radius: int) -> Image.Image:
    """Horizontal dilation of a 0/255 L image: each ink pixel stretches
    `radius` px left and right. Implemented in one pass over bytes."""
    w, h = bwim.size
    data = bwim.tobytes()
    out = bytearray(w * h)
    for y in range(h):
        base = y * w
        row = data[base:base + w]
        orow = bytearray(w)
        xs = [x for x in range(w) if row[x]]
        for x in xs:
            x0 = max(0, x - radius)
            x1 = min(w, x + radius + 1)
            for xx in range(x0, x1):
                orow[xx] = 255
        out[base:base + w] = orow
    return Image.frombytes("L", (w, h), bytes(out))


def segment_digits(im: Image.Image, invert: bool = False, merge_gap: int = 1) -> List[Tuple]:
    """Split a number field into per-glyph bitmaps via column projection.

    Returns list of (bitmap, w_ratio, h_ratio, bottom_ratio) per glyph,
    ratios measured in original field coordinates — digits are tall,
    decimal dots are short and bottom-aligned, letters are filtered later
    by template confidence.
    merge_gap is the maximum empty-column gap inside one glyph (real
    client digits need ~4-6 in 2x-scaled coordinates).
    """
    g = im.convert("L")
    w, h = g.size
    # binarize once in C, then use bytes for fast column sums
    if invert:
        bwim = g.point(lambda v: 255 if v > 128 else 0)
    else:
        bwim = g.point(lambda v: 255 if v < 128 else 0)

    data = bwim.tobytes()  # row-major, 0 or 255
    cols = [0] * w
    for yy in range(h):
        row = data[yy * w:(yy + 1) * w]
        for x in range(w):
            if row[x]:
                cols[x] += 1
    maxcol = max(cols) if cols else 0
    # bridge empty columns sandwiched by dense ink within merge_gap px on
    # BOTH sides: compression pinholes inside a glyph erase whole columns,
    # but the gap between two glyphs has dense ink on one side only, so
    # inter-glyph spacing is preserved even when merge_gap is generous.
    if merge_gap > 1 and maxcol > 0:
        dense = max(2, int(maxcol * 0.20))
        for x in range(w):
            if cols[x]:
                continue
            left = right = False
            for d in range(1, merge_gap + 1):
                if x - d >= 0 and cols[x - d] >= dense:
                    left = True
                    break
            for d in range(1, merge_gap + 1):
                if x + d < w and cols[x + d] >= dense:
                    right = True
                    break
            if left and right:
                cols[x] = 1
    runs: List[Tuple[int, int]] = []
    x = 0
    while x < w:
        if cols[x] > 0:
            x0 = x
            while x < w and cols[x] > 0:
                x += 1
            runs.append((x0, x))
        else:
            x += 1
    # merge runs separated by at most 1px. Larger pinholes were already
    # bridged in the column profile above (dense-ink-both-sides test), so
    # anything still separated by 2+ px here is a true inter-glyph gap.
    merged: List[Tuple[int, int]] = []
    for r in runs:
        if merged and r[0] - merged[-1][1] <= 1:
            merged[-1] = (merged[-1][0], r[1])
        else:
            merged.append(r)
    glyphs = []
    for x0, x1 in merged:
        if x1 - x0 < 1:
            continue
        crop = im.crop((x0, 0, x1, h))
        bmp = to_bitmap(crop, invert=invert)
        if not bmp:
            continue
        # vertical extent of ink inside the field, original coords
        cb = bwim.crop((x0, 0, x1, h)).tobytes()
        cw = x1 - x0
        ys = []
        for yy in range(h):
            row = cb[yy * cw:(yy + 1) * cw]
            if any(row):
                ys.append(yy)
        if not ys:
            continue
        y_top, y_bot = ys[0], ys[-1]
        glyphs.append((bmp,
                       (x1 - x0) / max(h, 1),
                       (y_bot - y_top + 1) / max(h, 1),
                       (y_bot + 1) / max(h, 1)))
    return glyphs


def load_layout(path: str = LAYOUT_PATH, preset: Optional[str] = None) -> dict:
    """Read layout.json and return the active (or named) preset."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    name = preset or data.get("active", "sim_1280x720")
    out = dict(data["presets"][name])
    out["name"] = name
    return out


def slot_is_card(im: Image.Image, x: int, y: int, w: int, h: int) -> bool:
    """Slot holds a face-up card when its top-right corner is white.

    GG-style layouts put rank+suit in the top-LEFT and the pip center/low,
    so the top-right quadrant is blank white on every card and felt-colored
    on every empty slot — a one-region test with no overlap.
    """
    x0, y0 = x + int(w * 0.62), y + int(h * 0.06)
    x1, y1 = x + int(w * 0.92), y + int(h * 0.30)
    if x1 > im.size[0] or y1 > im.size[1]:
        return False
    px = im.convert("RGB").load()
    white = total = 0
    for yy in range(y0, y1, 2):
        for xx in range(x0, x1, 2):
            r, g, b = px[xx, yy]
            total += 1
            if r > 200 and g > 200 and b > 195:
                white += 1
    return total > 0 and white / total > 0.8


def color_ink_bitmap(box: Image.Image) -> List[List[int]]:
    """Color-aware ink bitmap of a card-corner crop.

    Real poker clients draw red ink for hearts/diamonds. Red luminance sits
    very close to the 128 binarize threshold of to_bitmap(), so JPEG noise
    in the white card body bleeds into the probe and mangles glyph edges.
    Classifying ink by chroma (red-dominant or all-channels-dark) yields a
    clean mask for both ink colors; the bitmap pipeline is unchanged.
    On synthetic white-on-black simulator output the black-ink branch
    reproduces the old grayscale result exactly.
    """
    box = box.convert("RGB")
    w, h = box.size
    rb, gb, bb = box.split()
    rdb, gdb, bdb = rb.tobytes(), gb.tobytes(), bb.tobytes()
    mb = bytearray(w * h)
    for i in range(w * h):
        r = rdb[i]; g = gdb[i]; b = bdb[i]
        if r > 110 and r > g + 45 and r > b + 45:
            mb[i] = 255      # red ink
        elif r < 110 and g < 110 and b < 110:
            mb[i] = 255      # black ink
    mask = Image.frombytes("L", (w, h), bytes(mb))
    return to_bitmap(mask, invert=True)


def recognize_card(im: Image.Image, x: int, y: int, w: int, h: int,
                   layout: dict, bank: TemplateBank,
                   kind: str = "board") -> Tuple[Optional[int], float]:
    """Recognize one face-up card slot -> (card int or None, confidence).

    kind selects optional per-slot-kind roi overrides in layout
    (hero_rank_roi etc.) - real clients render hero cards larger than
    board cards, so one shared roi cannot frame both exactly.
    """
    if not slot_is_card(im, x, y, w, h):
        return None, 0.0
    rx, ry, rw, rh = layout.get(kind + "_rank_roi", layout["rank_roi"])
    sx, sy, sw, sh = layout.get(kind + "_suit_roi", layout["suit_roi"])

    rank_box = im.crop((x + rx, y + ry, x + rx + rw, y + ry + rh))
    rbmp = color_ink_bitmap(rank_box)
    if not rbmp:
        return None, 0.0
    rank, rconf = bank.match(rbmp, "rank_")

    suit_box = im.crop((x + sx, y + sy, x + sx + sw, y + sy + sh)).convert("RGB")
    # split channels once, then combine in C via point ops
    ch_r, ch_g, ch_b = suit_box.split()
    # red ink: r bright and dominant; black ink: all channels dark.
    # implement with per-pixel python only over the tiny roi but reading
    # three planes as bytes in one shot (much faster than load() triples)
    rb, gb, bb2 = ch_r.tobytes(), ch_g.tobytes(), ch_b.tobytes()
    wpix = suit_box.size[0]
    hpix = suit_box.size[1]
    mask_bytes = bytearray(wpix * hpix)
    red_ink = black_ink = 0
    for i in range(wpix * hpix):
        r = rb[i]; g = gb[i]; b = bb2[i]
        is_red = r > 110 and r > g + 45 and r > b + 45
        is_black = r < 110 and g < 110 and b < 110
        if is_red:
            red_ink += 1
            mask_bytes[i] = 255
        elif is_black:
            black_ink += 1
            mask_bytes[i] = 255
    mask = Image.frombytes("L", suit_box.size, bytes(mask_bytes))
    sbmp = to_bitmap(mask, invert=True)  # ink is bright in mask
    # decide color first, then shape-match only within that color pair:
    # {h,d} red, {s,c} black. Avoids shape confusion across colors and
    # keeps shape decisive within the pair.
    if red_ink > black_ink * 2:
        candidates = ("h", "d")
    elif black_ink > red_ink * 2:
        candidates = ("s", "c")
    else:
        candidates = ("s", "h", "d", "c")
    suit_g, sconf = "", 0.0
    if sbmp:
        for cand in candidates:
            tpl = bank.glyphs.get("suitv_" + cand)
            if tpl is None:
                continue
            sc = _similarity(sbmp, tpl)
            if sc > sconf:
                suit_g, sconf = cand, sc
    if not suit_g:
        suit_g, sconf = candidates[0], 0.0
    if rank not in RANKS:
        return None, 0.0
    card = RANKS.index(rank) * 4 + SUITS.index(suit_g)
    return card, min(rconf, sconf)


def chroma_mask_image(box: Image.Image, mode: str) -> Image.Image:
    """L-mode ink mask for colored text on dark felt.

    Real clients render amounts in saturated yellow or bright white over a
    near-black panel; grayscale inversion picks up every mid-bright noise
    pixel. Chroma masks keep only true text pixels:
      yellow: r,g high and balanced, b low
      white : all channels high and balanced
    """
    box = box.convert("RGB")
    w, h = box.size
    rb, gb, bb = box.split()
    rdb, gdb, bdb = rb.tobytes(), gb.tobytes(), bb.tobytes()
    mb = bytearray(w * h)
    for i in range(w * h):
        r = rdb[i]; g = gdb[i]; b = bdb[i]
        if mode == "yellow":
            # saturated yellow digits survive JPEG as r,g dominant over b;
            # stroke interiors can erode to olive (r,g ~100-200), so the
            # chroma test is dominance-based rather than absolute.
            if r > 90 and g > 80 and r > b + 28 and g > b + 20:
                mb[i] = 255
        elif mode == "white":
            if r > 140 and g > 140 and b > 140 and abs(r - g) < 30 and abs(g - b) < 30:
                mb[i] = 255
    return Image.frombytes("L", (w, h), bytes(mb))


def recognize_number(im: Image.Image, rect, invert: bool, bank: TemplateBank,
                     mask_mode: Optional[str] = None) -> Tuple[float, str, float]:
    """OCR a pure-number field -> (value, raw_text, mean confidence).

    Geometry rules: glyphs with height_ratio < 0.45 sitting in the lower
    half are decimal dots; everything else is template-matched against
    digit glyphs, letters drop out by low confidence.
    mask_mode "yellow"/"white" switches binarization to a chroma mask.
    """
    x, y, w, h = rect
    box = im.crop((x, y, x + w, y + h))
    box = box.resize((w * 2, h * 2), Image.BILINEAR)
    if mask_mode in ("yellow", "white"):
        box = chroma_mask_image(box, mask_mode)
        invert = True
    glyphs = segment_digits(box, invert=invert, merge_gap=3 if mask_mode else 1)
    text = ""
    confs = []
    for bmp, wr, hr, br in glyphs:
        if hr < 0.45 and br > 0.6:
            # short bottom-aligned glyph: thousands comma or decimal dot.
            # either way it never changes the integer part of the value;
            # emit a separator that the numeric parser skips.
            text += ","
            confs.append(0.8)
            continue
        if hr < 0.4:
            text += " "   # noise/speck
            continue
        ch, conf = bank.match(bmp, "digit_")
        ch = "." if ch == "dot" else ch
        wd = len(bmp[0]) if bmp else 0
        # real-client digits are wide (aspect ~0.65-0.8); only drop slivers
        # (wr < 0.28 = narrower than a digit '1') or hopeless matches.
        if conf < 0.40 or wr < 0.28 or ch == ".":
            text += " "   # letters, ligatures, icons, noise slivers
            continue
        text += ch
        confs.append(conf)
    num = ""
    started = False
    for c in text:
        if c == ",":
            # thousands separator inside or before the number: skip, never
            # terminates the run (a real decimal dot is emitted as ".")
            continue
        if c.isdigit() or (c == "." and started and "." not in num):
            num += c
            started = True
        elif started:
            break
    try:
        val = float(num) if num else 0.0
    except ValueError:
        val = 0.0
    conf = sum(confs) / len(confs) if confs else 0.0
    return val, text, conf


def coerce_image(source, size: Optional[Tuple[int, int]] = None) -> Image.Image:
    """Accept a path, PIL Image, or raw RGBA/RGB byte buffer -> RGB PIL Image.

    Android path: Bitmap.copyPixelsToBuffer -> bytes, passed with `size`
    (width, height) and assumed RGBA_8888 stride width*4.
    """
    if isinstance(source, str):
        return Image.open(source).convert("RGB")
    if isinstance(source, Image.Image):
        return source.convert("RGB")
    if isinstance(source, (bytes, bytearray)):
        if size is None:
            raise ValueError("size=(w,h) required for byte-buffer frames")
        w, h = size
        buf = bytes(source)
        if len(buf) == w * h * 4:
            return Image.frombytes("RGBA", (w, h), buf).convert("RGB")
        if len(buf) == w * h * 3:
            return Image.frombytes("RGB", (w, h), buf)
        raise ValueError(f"buffer size {len(buf)} does not match {w}x{h} RGBA/RGB")
    raise TypeError(f"unsupported frame source: {type(source)}")


def detect_board_slots(im, layout):
    """Dynamically locate board-card left x positions by scanning white card
    bodies. GG centers the board row, so absolute x shifts with card count.
    Falls back to layout xs when nothing is found."""
    bc = layout["board_cards"]
    y = bc["y"] + int(bc.get("scan_dy", 2))  # below rank digits, above center pip
    wcard = bc["w"]
    x_start = bc.get("scan_x0", max(0, bc["xs"][0] - wcard))
    x_end = bc.get("scan_x1", min(im.size[0], bc["xs"][-1] + wcard * 2))
    px = im.convert("RGB").load()
    runs = []
    cur = None
    for x in range(int(x_start), int(x_end)):
        r, g, b = px[x, y]
        white = r > 200 and g > 200 and b > 195
        if white and cur is None:
            cur = x
        elif not white and cur is not None:
            if x - cur > wcard * 0.5:
                runs.append((cur, x))
            cur = None
    if cur is not None and x_end - cur > wcard * 0.5:
        runs.append((cur, int(x_end)))
    if not runs:
        return list(bc["xs"])
    merged = []
    for a, b in runs:
        if merged and a - merged[-1][1] <= wcard * 0.18:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    xs = [a for a, _ in merged]
    return xs if xs else list(bc["xs"])


def _scale_layout(layout, sx, sy):
    """Return a copy of layout with all pixel coords scaled by (sx, sy)."""
    import copy
    lay = copy.deepcopy(layout)
    def sx_(v): return int(round(v * sx))
    def sy_(v): return int(round(v * sy))
    for key in ("board_cards", "hero_cards"):
        if key in lay:
            c = lay[key]
            c["y"] = sy_(c["y"]); c["w"] = sx_(c["w"]); c["h"] = sy_(c["h"])
            c["xs"] = [sx_(x) for x in c["xs"]]
            if "scan_x0" in c: c["scan_x0"] = sx_(c["scan_x0"])
            if "scan_x1" in c: c["scan_x1"] = sx_(c["scan_x1"])
    for roi_key in ("rank_roi", "suit_roi", "board_suit_roi", "hero_suit_roi"):
        if roi_key in lay:
            r = lay[roi_key]
            lay[roi_key] = [sx_(r[0]), sy_(r[1]), sx_(r[2]), sy_(r[3])]
    for key, roi in lay.get("number_rois", {}).items():
        if "rect" in roi:
            r = roi["rect"]
            roi["rect"] = [sx_(r[0]), sy_(r[1]), sx_(r[2]), sy_(r[3])]
    for br in lay.get("bet_rois", []):
        if "rect" in br:
            r = br["rect"]
            br["rect"] = [sx_(r[0]), sy_(r[1]), sx_(r[2]), sy_(r[3])]
    return lay


def analyze_screenshot(source, layout: Optional[dict] = None,
                       bank: Optional[TemplateBank] = None) -> GameState:
    """Analyze one screenshot (path or PIL Image) into a GameState.

    Absent card slots simply produce empty lists; OCR failures yield 0.0.
    """
    im = coerce_image(source)
    layout = layout or load_layout()
    bank = bank or TemplateBank()
    # resolution adaptation: layout coords are calibrated for the reference
    # resolution in layout["resolution"]; scale every coordinate to the actual
    # frame size so a differently-sized capture stays aligned.
    ref = layout.get("resolution")
    if ref and ref[0] and im.size[0] and (ref[0] != im.size[0] or ref[1] != im.size[1]):
        layout = _scale_layout(layout, im.size[0] / ref[0], im.size[1] / ref[1])
    st = GameState()
    confs: List[float] = []
    raw: Dict = {"cards": [], "numbers": {}}

    bc = layout["board_cards"]
    board_xs = detect_board_slots(im, layout) if bc.get("dynamic", True) else list(bc["xs"])
    for i, cx in enumerate(board_xs):
        card, conf = recognize_card(im, cx, bc["y"], bc["w"], bc["h"], layout, bank, kind="board")
        if card is not None:
            st.board_cards.append(card)
            confs.append(conf)
            raw["cards"].append({"slot": "board%d" % i, "conf": round(conf, 2)})

    hc = layout["hero_cards"]
    for i, cx in enumerate(hc["xs"]):
        card, conf = recognize_card(im, cx, hc["y"], hc["w"], hc["h"], layout, bank, kind="hero")
        if card is not None:
            st.hero_cards.append(card)
            confs.append(conf)
            raw["cards"].append({"slot": "hero%d" % i, "conf": round(conf, 2)})

    nrois = layout.get("number_rois", {})
    for key in ("pot", "hero_stack", "to_call"):
        if key not in nrois:
            continue
        roi = nrois[key]
        val, text, conf = recognize_number(im, roi["rect"], roi.get("invert", False), bank,
                                           mask_mode=roi.get("mask"))
        setattr(st, key, val)
        confs.append(conf)
        raw["numbers"][key] = {"text": text, "value": val, "conf": round(conf, 2)}

    for br in layout.get("bet_rois", []):
        val, text, conf = recognize_number(im, br["rect"], False, bank)
        if val > 0:
            st.bets.append(val)

    n_board = len(st.board_cards)
    st.street = {0: "preflop", 3: "flop", 4: "turn", 5: "river"}.get(n_board, "unknown")
    st.facing_raise = st.to_call > 0

    # action position: brightest seat dot = active; lowest hint on screen = hero
    hints = layout.get("seat_hints", [])
    if hints:
        ai = layout.get("action_indicator", {})
        r = ai.get("radius", 20)
        best_i, best_v = 0, -1.0
        for i, (sx, sy) in enumerate(hints):
            box = im.crop((max(0, sx - r), max(0, sy - r), sx + r, sy + r)).convert("RGB")
            px = box.load()
            tot = n = 0
            for yy in range(0, box.size[1], 2):
                for xx in range(0, box.size[0], 2):
                    rr, gg, _b = px[xx, yy]
                    tot += rr + gg
                    n += 1
            if n and tot / n > best_v:
                best_v, best_i = tot / n, i
        hero_seat = max(range(len(hints)), key=lambda i: hints[i][1])
        st.num_players = len(hints)
        st.position = {0: "BB", 1: "UTG", 2: "BTN"}.get(hero_seat, "BTN") if len(hints) == 3 else "BTN"
        raw["active_seat"] = best_i
        raw["hero_seat"] = hero_seat

    st.confidence = sum(confs) / len(confs) if confs else 0.0
    st.raw = raw
    return st


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) > 1 and sys.argv[1] == "gen-templates":
        generate_templates()
        print("templates generated in", TEMPLATE_DIR)
    else:
        path = sys.argv[1] if len(sys.argv) > 1 else None
        if not path:
            print("usage: vision.py <screenshot.png> | vision.py gen-templates")
            raise SystemExit(1)
        st = analyze_screenshot(path)
        print(json.dumps(st.to_dict(), indent=1, ensure_ascii=False))
