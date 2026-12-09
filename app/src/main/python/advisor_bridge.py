"""advisor_bridge.py — Chaquopy entry point inside the Android APK.

Wraps vision.analyze_screenshot + engine.get_advice for the Kotlin side:
`analyze_frame(rgba_bytes, width, height) -> "ACTION|size|equity|reasoning"`

The poker_advisor algorithm modules (engine.py, vision.py, suits.py) are
bundled next to this file in src/main/python and importable by name.
"""
from __future__ import annotations

import logging
import random
import traceback

import os

# Chaquopy exposes the app-private files dir through the host activity;
# the Kotlin side can also inject it. Default to a writable tmp path.
# Templates ship next to this file in src/main/python/templates_real/.
# Chaquopy unpacks the python dir onto the app-private storage at runtime,
# so the real templates are reachable by path relative to this file.
_HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("POKER_ADVISOR_TEMPLATE_DIR",
                      os.path.join(_HERE, "templates_real"))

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


def analyze_frame(buf, width, height):
    """Analyze one tight-packed RGBA frame; return the overlay wire string.

    De-dupes identical game states so the overlay doesn't flicker the same
    advice every tick; returns "skip" when nothing changed.
    """
    global _last_key
    try:
        _ensure_init()
        im = vision.coerce_image(bytes(buf), size=(int(width), int(height)))
        global _frames
        try:
            _frames += 1
        except NameError:
            _frames = 1
        st = vision.analyze_screenshot(im, layout=_layout, bank=_bank)
        key = (tuple(st.hero_cards), tuple(st.board_cards),
               round(st.pot, 1), round(st.to_call, 1))

        def _fmt(cards):
            return "".join(vision.RANKS[c // 4] + vision.SUITS[c % 4] for c in cards)

        # Diagnostic first: always surface what was actually recognized plus
        # the real capture resolution, so field calibration needs no adb.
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
