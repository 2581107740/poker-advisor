"""advisor_bridge.py — Chaquopy entry point inside the Android APK.

Wraps vision.analyze_screenshot + engine.get_advice for the Kotlin side:
`analyze_frame(rgba_bytes, width, height) -> "ACTION|size|equity|reasoning"`

Chaquopy packages python files into APK assets; __file__ is a virtual asset
path, NOT a real filesystem location, so reading sibling PNG/JSON via os.path
fails silently -> TemplateBank fell back to font templates and recognition
collapsed. Fix: bake template PNGs + layout into embedded_assets (python bytes
loaded as a module) and materialize them into a REAL writable files dir on
first run, then point the template/layout env vars there.
"""
from __future__ import annotations

import logging
import os
import random
import traceback

import embedded_assets

_REAL_ASSET_DIR = os.path.join(os.path.expanduser("~"), "pa_assets")
_TPL_DIR = os.path.join(_REAL_ASSET_DIR, "templates_real")
_LAYOUT_FILE = os.path.join(_REAL_ASSET_DIR, "layout.json")


ASSET_ERROR = ""


def _writable_home():
    """Pick a genuinely writable base dir inside the Android app sandbox.
    expanduser("~") is unreliable on Android; prefer the app files dir that
    Chaquopy guarantees, falling back through a few candidates."""
    cands = []
    h = os.path.expanduser("~")
    if h and h not in ("/", "~"):
        cands.append(h)
    cands.append("/data/data/com.pokeradvisor.app/files")
    cands.append("/data/user/0/com.pokeradvisor.app/files")
    for c in cands:
        try:
            os.makedirs(c, exist_ok=True)
            probe = os.path.join(c, ".wprobe")
            with open(probe, "w") as fh:
                fh.write("x")
            os.remove(probe)
            return c
        except Exception:
            continue
    return cands[-1]


def _materialize_assets():
    global ASSET_ERROR, _REAL_ASSET_DIR, _TPL_DIR, _LAYOUT_FILE
    try:
        base = _writable_home()
        _REAL_ASSET_DIR = os.path.join(base, "pa_assets")
        _TPL_DIR = os.path.join(_REAL_ASSET_DIR, "templates_real")
        _LAYOUT_FILE = os.path.join(_REAL_ASSET_DIR, "layout.json")
        os.makedirs(_TPL_DIR, exist_ok=True)
        have = os.path.isdir(_TPL_DIR) and any(f.startswith("rank_") for f in os.listdir(_TPL_DIR))
        if not have:
            embedded_assets.write_to_dir(_TPL_DIR)
        embedded_assets.write_layout(_LAYOUT_FILE)
        n = len(os.listdir(_TPL_DIR)) if os.path.isdir(_TPL_DIR) else 0
        ASSET_ERROR = "" if n > 0 else "no_tpl_written"
    except Exception as e:
        ASSET_ERROR = type(e).__name__ + ":" + str(e)[:30]
    os.environ["POKER_ADVISOR_TEMPLATE_DIR"] = _TPL_DIR
    os.environ["POKER_ADVISOR_LAYOUT"] = _LAYOUT_FILE


_materialize_assets()

import engine
import vision

log = logging.getLogger("advisor_bridge")

_layout = None
_bank = None
_rng = random.Random()
_last_key = None


def _ensure_init():
    global _layout, _bank
    if _layout is None:
        _layout = vision.load_layout()
    if _bank is None:
        _bank = vision.TemplateBank()


def _fmt(cards):
    return "".join(vision.RANKS[c // 4] + vision.SUITS[c % 4] for c in cards)


def selftest():
    """Boot-time in-app sanity check on the baked real frame. Returns a short
    wire string the overlay can show, proving templates/layout/vision work
    inside the APK before any live capture."""
    try:
        _ensure_init()
        import embedded_sample
        import io as _io
        from PIL import Image as _Image
        im = _Image.open(_io.BytesIO(embedded_sample.jpeg_bytes())).convert("RGB")
        st = vision.analyze_screenshot(im, layout=_layout, bank=_bank)
        nt = len(getattr(_bank, "glyphs", {}) or {})
        return (f"selftest|0|{st.confidence:.0%}|tpl{nt} "
                f"h{len(st.hero_cards)}b{len(st.board_cards)} "
                + _fmt(st.hero_cards) + "/" + _fmt(st.board_cards))
    except Exception as e:
        return "selferr|0|0|" + type(e).__name__ + ":" + str(e)[:40]


def analyze_frame(buf, width, height):
    """Analyze one tight-packed RGBA frame; return the overlay wire string.

    De-dupes identical game states so the overlay doesn't flicker the same
    advice every tick; returns "skip" when nothing changed.
    """
    global _last_key
    try:
        _ensure_init()
        im = vision.coerce_image(bytes(buf), size=(int(width), int(height)))
        st = vision.analyze_screenshot(im, layout=_layout, bank=_bank)
        key = (tuple(st.hero_cards), tuple(st.board_cards),
               round(st.pot, 1), round(st.to_call, 1))

        # Diagnostic first: always surface what was recognized plus the real
        # capture resolution, so field calibration needs no adb.
        if len(st.hero_cards) != 2:
            nt = len(getattr(_bank, "glyphs", {}) or {})
            tag = f"tpl{nt}" + ("/" + ASSET_ERROR if ASSET_ERROR else "")
            diag = (f"res{int(width)}x{int(height)} h{len(st.hero_cards)}"
                    f"b{len(st.board_cards)} {tag} " + _fmt(st.hero_cards) + "/" + _fmt(st.board_cards))
            if diag != _last_key:
                _last_key = diag
                return f"scan|0|{st.confidence:.0%}|{diag}"
            return "skip"
        if key == _last_key:
            return "skip"
        _last_key = key
        adv = engine.get_advice(st, rng=_rng)
        reasons = " / ".join(adv.reasoning[:3])
        hand = _fmt(st.hero_cards) + "/" + _fmt(st.board_cards)
        return f"{adv.action}|{adv.sizing:g}|{adv.equity:.0%}|{hand} " + reasons
    except Exception as e:
        log.error("analyze_frame failed\n%s", traceback.format_exc())
        return "err|0|0|" + type(e).__name__ + ":" + str(e)[:40]
