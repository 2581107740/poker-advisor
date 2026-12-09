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


def _materialize_assets():
    try:
        os.makedirs(_TPL_DIR, exist_ok=True)
        have = any(f.startswith("rank_") for f in os.listdir(_TPL_DIR))
        if not have:
            embedded_assets.write_to_dir(_TPL_DIR)
        embedded_assets.write_layout(_LAYOUT_FILE)
    except Exception:
        pass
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
            diag = (f"res{int(width)}x{int(height)} h{len(st.hero_cards)}"
                    f"b{len(st.board_cards)} " + _fmt(st.hero_cards) + "/" + _fmt(st.board_cards))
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
