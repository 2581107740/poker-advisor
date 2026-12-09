"""engine.py — Texas Hold'em strategy engine (pure stdlib).

Components:
  * hand evaluator         — exact 5-of-n ranking, microseconds per eval
  * monte carlo equity     — random-rollout win/tie probability
  * preflop strategy table — 169 canonical hand classes x positions
  * postflop heuristic     — equity + pot-odds EV driven decision rules
  * get_advice(state)      — top-level interface returning Advice

Card ints: 0..51 = rank*4 + suit, rank 0=2..12=A, suit 0=s 1=h 2=d 3=c.

Performance note: the evaluator is tuned for pure-python speed — direct
integer math, no itertools in the hot loop, comb(7,5)=21 combos unrolled
through index tables. 2000 heads-up river rollouts ~= 1-2s; flop/preflop
paths use fewer iterations to stay interactive (see get_advice).
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from itertools import combinations
from typing import List, Optional, Tuple

RANKS = "23456789TJQKA"
SUITS = "shdc"
SUIT_GLYPH = {"s": "\u2660", "h": "\u2665", "d": "\u2666", "c": "\u2663"}

# 21 ways to pick 5 of 7 (index tuples), precomputed once
COMBOS_7 = tuple(combinations(range(7), 5))
COMBOS_6 = tuple(combinations(range(6), 5))
COMBOS_5 = ((0, 1, 2, 3, 4),)


def card_str(c: int) -> str:
    """Human readable card, e.g. 'A' + spade glyph."""
    return RANKS[c // 4] + SUIT_GLYPH[SUITS[c % 4]]


def parse_card(text: str) -> int:
    """Parse 'As', 'Th', '7d' (case-insensitive) to card int."""
    return RANKS.index(text[0].upper()) * 4 + SUITS.index(text[1].lower())


# ---------------------------------------------------------------- evaluator

def evaluate5(cards) -> int:
    """Rank of a 5-card hand. Higher is better; compare by integer.

    Score = (category << 20) | tiebreak. Categories: 8 straight-flush,
    7 quads, 6 full-house, 5 flush, 4 straight, 3 trips, 2 two-pair,
    1 pair, 0 high-card.
    """
    cnt = [0] * 13
    s0 = cards[0] % 4
    flush = True
    for c in cards:
        cnt[c // 4] += 1
        if c % 4 != s0:
            flush = False

    mask = 0
    for c in cards:
        mask |= 1 << (c // 4)
    straight_high = -1
    for hi in range(12, 3, -1):
        if (mask >> (hi - 4)) & 0b11111 == 0b11111:
            straight_high = hi
            break
    if straight_high < 0 and cnt[12] and cnt[0] and cnt[1] and cnt[2] and cnt[3]:
        straight_high = 3  # wheel

    order = sorted(range(13), key=lambda r: (cnt[r], r), reverse=True)
    tb = 0
    for r in order:
        cr = cnt[r]
        for _ in range(cr):
            tb = (tb << 4) | r

    counts = sorted(cnt, reverse=True)
    if straight_high >= 0 and flush:
        return (8 << 20) | straight_high
    if counts[0] == 4:
        return (7 << 20) | tb
    if counts[0] == 3 and counts[1] == 2:
        return (6 << 20) | tb
    if flush:
        return (5 << 20) | tb
    if straight_high >= 0:
        return (4 << 20) | straight_high
    if counts[0] == 3:
        return (3 << 20) | tb
    if counts[0] == 2 and counts[1] == 2:
        return (2 << 20) | tb
    if counts[0] == 2:
        return (1 << 20) | tb
    return tb


def straight_top(m: int) -> int:
    for hi in range(12, 3, -1):
        if (m >> (hi - 4)) & 0b11111 == 0b11111:
            return hi
    if (m & 0b1000000001111) == 0b1000000001111:  # A + 2,3,4,5 wheel
        return 3
    return -1


def eval7(c0, c1, c2, c3, c4, c5, c6) -> int:
    """Best 5-of-7 rank in a single pass (no combo enumeration).

    Correct hold\'em tiebreaks: category-aware construction, flush uses only
    the flush suit\'s ranks.
    """
    cnt = [0] * 13
    suit_cnt = [0] * 4
    suit_mask = [0] * 4
    for c in (c0, c1, c2, c3, c4, c5, c6):
        r = c >> 2
        s = c & 3
        cnt[r] += 1
        suit_cnt[s] += 1
        suit_mask[s] |= 1 << r

    mask = 0
    for r in range(13):
        if cnt[r]:
            mask |= 1 << r

    flush_suit = -1
    for s in range(4):
        if suit_cnt[s] >= 5:
            flush_suit = s
            break

    # straight-flush?
    if flush_suit >= 0:
        st = straight_top(suit_mask[flush_suit])
        if st >= 0:
            return (8 << 20) | st

    # rank grouping: (count, rank) lists for category construction
    quads = [r for r in range(12, -1, -1) if cnt[r] == 4]
    trips = [r for r in range(12, -1, -1) if cnt[r] == 3]
    pairs = [r for r in range(12, -1, -1) if cnt[r] == 2]
    singles = [r for r in range(12, -1, -1) if cnt[r] == 1]

    def nibbles(rs) -> int:
        tb = 0
        for r in rs:
            tb = (tb << 4) | r
        return tb

    if quads:
        kicker = max(trips + pairs + singles)
        return (7 << 20) | nibbles([quads[0]] * 4 + [kicker])
    if trips and (len(trips) > 1 or pairs):
        pair_r = trips[1] if len(trips) > 1 else pairs[0]
        return (6 << 20) | nibbles([trips[0]] * 3 + [pair_r] * 2)
    if flush_suit >= 0:
        fm = suit_mask[flush_suit]
        fr = [r for r in range(12, -1, -1) if (fm >> r) & 1][:5]
        return (5 << 20) | nibbles(fr)
    st = straight_top(mask)
    if st >= 0:
        return (4 << 20) | st
    if trips:
        pool = sorted(pairs + singles, reverse=True)
        return (3 << 20) | nibbles([trips[0]] * 3 + pool[:2])
    if len(pairs) >= 2:
        pool = ([pairs[2]] if len(pairs) > 2 else []) + singles
        kicker = max(pool)
        return (2 << 20) | nibbles([pairs[0]] * 2 + [pairs[1]] * 2 + [kicker])
    if pairs:
        return (1 << 20) | nibbles([pairs[0]] * 2 + singles[:3])
    return nibbles(singles[:5])


_CATEGORY_NAMES = [
    "high card", "one pair", "two pair", "three of a kind", "straight",
    "flush", "full house", "four of a kind", "straight flush",
]


def eval_best_score(cards) -> int:
    """Best 5-of-n score for n in 5..7 (single pass for 7)."""
    n = len(cards)
    if n == 7:
        return eval7(cards[0], cards[1], cards[2], cards[3], cards[4], cards[5], cards[6])
    if n == 5:
        return evaluate5(tuple(cards))
    best = -1
    e5 = evaluate5
    for idx in COMBOS_6:
        v = e5((cards[idx[0]], cards[idx[1]], cards[idx[2]], cards[idx[3]], cards[idx[4]]))
        if v > best:
            best = v
    return best


def evaluate_best(cards: List[int]) -> Tuple[int, str]:
    """(score, category label) for 2..7 cards; coarse preflop score for <5."""
    if len(cards) < 5:
        ranks = sorted((c // 4 for c in cards), reverse=True)
        pair = len(set(ranks)) < len(ranks)
        score = (1 << 20) | (ranks[0] << 4) if pair else (ranks[0] << 4) | (ranks[1] if len(ranks) > 1 else 0)
        return score, "pair" if pair else "unpaired"
    best = eval_best_score(cards)
    return best, _CATEGORY_NAMES[best >> 20]


def describe_hand(cards: List[int]) -> str:
    """'two pair'-style description of the best hand in 5-7 cards."""
    return evaluate_best(cards)[1]


# ---------------------------------------------------------------- monte carlo equity

# --- range-based equity (GTO-stage-1 upgrade) ------------------------------
# Instead of sampling villain cards uniformly at random, sample them from a
# plausible opening/calling range for the position that raised. This makes the
# equity estimate far more realistic postflop, because random equity massively
# overestimates weak hands (villain "could have anything" incl. trash he would
# never play). Ranges are standard GTO-ish opening ranges by position.

def _combos_for_classes(classes):
    """Expand range-class tokens like 'A5s','KTo','77','22+' into 2-card combos.
    Returns list of (c1,c2) card-int tuples. classes is an iterable of tokens."""
    out = []
    for tok in classes:
        tok = tok.strip()
        if not tok:
            continue
        out.extend(_expand_token(tok))
    # dedupe identical combos
    seen = set()
    res = []
    for c in out:
        key = (min(c), max(c)) if c[0] != c[1] else (c[0], c[0])
        if key in seen:
            continue
        seen.add(key)
        res.append(c)
    return res


def _expand_token(tok):
    """One range token -> list of (c1,c2) combos.
    Forms: '77' pair, 'A5s' suited, 'A5o' offsuit, 'A5' both, suffix '+' range."""
    combos = []
    plus = tok.endswith("+")
    if plus:
        tok = tok[:-1]
    if len(tok) >= 2 and tok[0] == tok[1] and tok[0] in RANKS:  # pair e.g. 77 / 77+
        r = RANKS.index(tok[0])
        ranks = range(r, 13) if plus else [r]
        for rr in ranks:
            for s1 in range(4):
                for s2 in range(s1 + 1, 4):
                    combos.append((rr * 4 + s1, rr * 4 + s2))
        return combos
    # two ranks + optional suitedness, e.g. A5s A5o A5
    if len(tok) < 2:
        return combos
    r1ch, r2ch = tok[0], tok[1]
    if r1ch not in RANKS or r2ch not in RANKS:
        return combos
    suited = tok.endswith("s")
    offsuit = tok.endswith("o")
    base1 = RANKS.index(r1ch)
    base2 = RANKS.index(r2ch)
    # '+' on a non-pair means "this rank or better as the high card" — approximated
    # by widening the lower rank upward (standard shorthand e.g. A5s+ = A5s..AKs).
    r2_range = range(base2, base1) if plus else [base2]
    for r2 in r2_range:
        if r2 >= base1:
            r2 = base1 - 1 if base1 > 0 else base1
        for s1 in range(4):
            for s2 in range(4):
                if r1ch == RANKS[base1] and base1 == r2:
                    continue
                if suited and s1 != s2:
                    continue
                if offsuit and s1 == s2:
                    continue
                combos.append((base1 * 4 + s1, r2 * 4 + s2))
    return combos


# Standard 9-max opening ranges by position (GTO-ish, ~tight-aggressive).
RANGE_BY_POSITION = {
    "UTG": ["77+", "A9s+", "KTs+", "QTs+", "JTs", "T9s", "AJo+", "KQo"],
    "MP":  ["55+", "A7s+", "K9s+", "Q9s+", "J9s+", "T9s", "98s", "AJo+", "KQo", "KJo"],
    "CO":  ["22+", "A2s+", "K8s+", "Q9s+", "J9s+", "T9s", "98s", "87s", "A9o+", "KTo+", "QTo+", "JTo"],
    "BTN": ["22+", "A2s+", "K5s+", "Q7s+", "J8s+", "T8s+", "98s", "87s", "76s", "A7o+", "K9o+", "Q9o+", "J9o+", "T9o"],
    "SB":  ["22+", "A2s+", "K7s+", "Q8s+", "J8s+", "T8s+", "98s", "87s", "A8o+", "KTo+", "QTo+"],
    "BB":  ["22+", "A2s+", "K2s+", "Q5s+", "J7s+", "T7s+", "97s+", "87s", "76s", "A2o+", "K8o+", "Q9o+"],
}


def villain_combos(position: str, facing_raise: bool) -> List[Tuple[int, int]]:
    """Pick a plausible villain range. When facing a raise the villain is the
    raiser (tight range by their position); when we face only calls, use the
    wide BB defend-ish range. Falls back to a default ~25% range."""
    if facing_raise:
        toks = RANGE_BY_POSITION.get(position, RANGE_BY_POSITION["MP"])
    else:
        toks = RANGE_BY_POSITION.get("BB")
    combos = _combos_for_classes(toks)
    return combos


def equity_vs_range(hero: List[int], board: List[int], position: str = "MP",
                    facing_raise: bool = True, iterations: int = 800,
                    rng: Optional[random.Random] = None) -> float:
    """Monte-carlo hero equity vs a positional opening range (single villain).

    Villain hole cards are drawn uniformly from the range combos (filtered to
    exclude cards colliding with hero/board); the remaining board is sampled
    from the rest of the deck. Falls back to random equity if range is empty.
    """
    rng = rng or random.Random()
    known = set(hero) | set(board)
    combos = [c for c in villain_combos(position, facing_raise)
              if c[0] not in known and c[1] not in known]
    if not combos:
        return equity_vs_random(hero, board, 1, iterations, rng)
    deck_all = list(range(52))
    need_board = 5 - len(board)
    ev = eval_best_score
    wins = ties = 0.0
    n = 0
    for _ in range(iterations):
        vc = combos[rng.randrange(len(combos))]
        v1, v2 = vc
        blocked = known | {v1, v2}
        deck = [c for c in deck_all if c not in blocked]
        if len(deck) < need_board:
            continue
        runout_add = rng.sample(deck, need_board) if need_board else []
        runout = board + runout_add
        hs = ev(hero + runout)
        vs = ev([v1, v2] + runout)
        n += 1
        if hs > vs:
            wins += 1.0
        elif hs == vs:
            ties += 1.0
    if n == 0:
        return equity_vs_random(hero, board, 1, iterations, rng)
    return (wins + ties * 0.5) / n


def equity_vs_random(hero: List[int], board: List[int], n_opponents: int = 1,
                     iterations: int = 1000, rng: Optional[random.Random] = None) -> float:
    """Monte-carlo hero equity (win + tie/2) vs `n_opponents` random hands.

    Pure-python throughput is ~15-25k 7-card evals/sec here; callers should
    size `iterations` accordingly (flop/turn/river ~500-1000 is plenty).
    """
    rng = rng or random.Random()
    known = set(hero) | set(board)
    deck = [c for c in range(52) if c not in known]
    need_board = 5 - len(board)
    sample = rng.sample
    ev = eval_best_score
    wins = ties = 0.0
    nb = need_board
    n2 = 2 * n_opponents
    b = board
    h = hero
    for _ in range(iterations):
        s = sample(deck, nb + n2)
        runout = b + s[:nb]
        hero_score = ev(h + runout)
        best_opp = -1
        for i in range(0, n2, 2):
            v = ev([s[nb + i], s[nb + i + 1]] + runout)
            if v > best_opp:
                best_opp = v
        if hero_score > best_opp:
            wins += 1.0
        elif hero_score == best_opp:
            ties += 1.0
    return (wins + ties * 0.5) / iterations


def equity_vs_hand(hero: List[int], villain: List[int], board: Optional[List[int]] = None,
                   iterations: int = 1000) -> float:
    """Monte-carlo hero equity vs one specific villain hand (used by tests)."""
    board = board or []
    rng = random.Random(42)
    known = set(hero) | set(villain) | set(board)
    deck = [c for c in range(52) if c not in known]
    need = 5 - len(board)
    ev = eval_best_score
    sample = rng.sample
    wins = ties = 0.0
    for _ in range(iterations):
        runout = board + sample(deck, need)
        h = ev(hero + runout)
        v = ev(villain + runout)
        if h > v:
            wins += 1.0
        elif h == v:
            ties += 1.0
    return (wins + ties * 0.5) / iterations


# ---------------------------------------------------------------- preflop tables

def hand_to_class(c1: int, c2: int) -> str:
    """Canonical 169-class key like 'AKs', 'KQo', '77' (higher rank first)."""
    r1, r2 = c1 // 4, c2 // 4
    s1, s2 = c1 % 4, c2 % 4
    if r1 == r2:
        return RANKS[r1] * 2
    hi, lo = max(r1, r2), min(r1, r2)
    return RANKS[hi] + RANKS[lo] + ("s" if s1 == s2 else "o")


def _expand(spec: str) -> List[str]:
    """Expand compact range notation: 'AA-77', 'A2s-AQs', 'AKo', 'A2s+', '77+'."""
    out: List[str] = []
    for token in spec.split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token[1:]:
            a, b = token.split("-")
            if len(a) == 2 and len(b) == 2 and a[0] == a[1]:  # pair range
                ra, rb = RANKS.index(a[0]), RANKS.index(b[0])
                for r in range(min(ra, rb), max(ra, rb) + 1):
                    out.append(RANKS[r] * 2)
            else:  # same first char, iterate second rank
                suffix = a[2:] if len(a) > 2 else ""
                first = a[0]
                ra = RANKS.index(a[1])
                rb = RANKS.index(b[1])
                for r in range(min(ra, rb), max(ra, rb) + 1):
                    out.append(first + RANKS[r] + suffix)
        elif token.endswith("+"):
            base = token[:-1]
            if len(base) == 2 and base[0] == base[1]:
                for r in range(RANKS.index(base[0]), 13):
                    out.append(RANKS[r] * 2)
            else:
                suffix = base[2:] if len(base) > 2 else ""
                first = base[0]
                for r in range(RANKS.index(base[1]), RANKS.index(first)):
                    out.append(first + RANKS[r] + suffix)
        else:
            out.append(token)
    return out


def _build_preflop() -> dict:
    """Position -> action -> hand classes. GTO-ish 9max 100bb single-raised pot."""
    t: dict = {p: {"raise": [], "call": [], "3bet": []}
               for p in ("UTG", "MP", "CO", "BTN", "SB", "BB")}

    t["UTG"]["raise"] = _expand("77+,ATs+,KTs+,QTs+,JTs,T9s,AKo,AQo")
    t["MP"]["raise"] = _expand("55+,A8s+,K9s+,Q9s+,J9s+,T9s,98s,AJo+,KQo")
    t["CO"]["raise"] = _expand("22+,A2s+,K8s+,Q8s+,J8s+,T8s+,98s,87s,76s,A9o+,KJo+,QJo,JTo,T9o")
    t["BTN"]["raise"] = _expand(
        "22+,A2s+,K2s+,Q4s+,J6s+,T6s+,96s+,86s+,76s,65s,54s,"
        "A2o+,K8o+,Q9o+,J9o+,T9o,98o")
    t["SB"]["raise"] = _expand(
        "22+,A2s+,K2s+,Q5s+,J7s+,T7s+,97s+,87s,76s,65s,"
        "A2o+,K9o+,Q9o+,J9o+,T9o,98o")
    t["BB"]["3bet"] = _expand("TT+,AKs,AKo")
    t["BB"]["call"] = _expand(
        "22-99,A2s-AQs,K5s+,Q7s+,J8s+,T8s+,98s,87s,76s,65s,"
        "A8o-AQo,KTo+,QTo+,JTo,T9o,98o")

    for p in ("UTG", "MP", "CO", "BTN", "SB"):
        t[p]["3bet"] = _expand("JJ+,AKs,AKo")
        t[p]["call"] = _expand("77-TT,AQs,AQo")
    return t


PREFLOP: dict = _build_preflop()

POSITIONS = ["UTG", "UTG+1", "MP", "LJ", "HJ", "CO", "BTN", "SB", "BB"]
_POS_CANON = {"UTG+1": "UTG", "LJ": "MP", "HJ": "MP"}


def canonical_position(pos: str) -> str:
    """Map any seat label onto the 6 table buckets."""
    pos = (pos or "MP").upper()
    return _POS_CANON.get(pos, pos if pos in PREFLOP else "MP")


def preflop_action(hero: List[int], position: str, facing_raise: bool = False) -> str:
    """fold / call / raise / 3bet for hero's class at position."""
    cls = hand_to_class(hero[0], hero[1])
    pos = canonical_position(position)
    tbl = PREFLOP[pos]
    if facing_raise:
        if cls in tbl["3bet"]:
            return "3bet"
        if cls in tbl["call"] or cls in tbl["raise"]:
            return "call"
        return "fold"
    if cls in tbl["raise"]:
        return "raise"
    if cls in tbl["call"]:
        return "call"
    return "fold"


# ---------------------------------------------------------------- postflop texture

def board_texture(board: List[int]) -> dict:
    """Texture metrics: flush/straight danger, paired, wetness 0..3."""
    ranks = sorted(c // 4 for c in board)
    suits = [c % 4 for c in board]
    suit_counts = [suits.count(s) for s in range(4)]
    max_suit = max(suit_counts) if suits else 0
    paired = len(set(ranks)) < len(ranks)
    uniq = sorted(set(ranks))
    gaps = sum(bb - aa - 1 for aa, bb in zip(uniq, uniq[1:])) if len(uniq) > 1 else 9
    connected = max(0, (len(uniq) - 1) - min(gaps, len(uniq) - 1)) if len(uniq) > 1 else 0
    wetness = (1 if max_suit >= 2 else 0) + (1 if connected >= 2 else 0) + (1 if paired else 0)
    return {
        "max_suit": max_suit,
        "paired": paired,
        "connected": connected,
        "high_card": max(ranks) if ranks else -1,
        "wetness": min(wetness, 3),
        "flush_possible": max_suit >= 3,
    }


# ---------------------------------------------------------------- advice

@dataclass
class Advice:
    """Engine output: chosen action plus explanation trail."""
    action: str            # fold/check/call/bet/raise/allin/3bet
    sizing: float          # bb preflop open, absolute chips elsewhere
    equity: float          # 0..1 monte-carlo estimate
    confidence: float      # 0..1 heuristic confidence
    reasoning: List[str] = field(default_factory=list)
    street: str = "preflop"


def _street(board: List[int]) -> str:
    return {0: "preflop", 3: "flop", 4: "turn", 5: "river"}.get(len(board), "unknown")


def get_advice(state, rng: Optional[random.Random] = None) -> Advice:
    """Produce an Advice for the given GameState (vision.GameState compatible).

    Flow: preflop -> table lookup; postflop -> monte-carlo equity vs pot
    odds with texture/position adjusted sizing. Duck-typed attrs required:
    hero_cards, board_cards, pot, to_call, hero_stack, position, num_players.
    """
    reasons: List[str] = []
    hero = list(state.hero_cards)
    board = list(state.board_cards)
    street = _street(board)
    pot = float(state.pot or 0.0)
    to_call = float(getattr(state, "to_call", 0.0) or 0.0)
    stack = float(state.hero_stack or 0.0)
    n_opp = max(1, int(state.num_players or 2) - 1)
    pos = canonical_position(getattr(state, "position", "MP"))

    if len(hero) != 2:
        return Advice("fold", 0.0, 0.0, 0.0,
                      ["no hero cards detected — nothing to advise"], street)

    iters = {"preflop": 400, "flop": 500, "turn": 600, "river": 800}.get(street, 500)
    facing = bool(getattr(state, "facing_raise", False)) or to_call > 0
    # GTO-stage1: when heads-up against a raiser, measure equity vs their
    # positional opening range instead of vs pure random — random equity
    # overestimates weak hands badly because real villains never play trash.
    if n_opp == 1 and facing:
        eq = equity_vs_range(hero, board, position=pos, facing_raise=True,
                             iterations=iters, rng=rng)
        reasons.append(f"equity vs {pos} range: {eq:.1%} ({iters} rollouts)")
    else:
        eq = equity_vs_random(hero, board, n_opponents=min(n_opp, 3),
                              iterations=iters, rng=rng)
        reasons.append(f"equity vs {n_opp} random hand(s): {eq:.1%} ({iters} rollouts)")

    # ---- preflop branch
    if street == "preflop":
        cls = hand_to_class(hero[0], hero[1])
        act = preflop_action(hero, pos, facing_raise=facing)
        reasons.append(f"hand class {cls} at {pos}" + (", facing a raise" if facing else ", unopened"))
        conf = 0.8
        if act in ("raise", "3bet"):
            # units: chips. opens are 2.5x the big blind; big blind unknown
            # from vision, so infer bb ~ pot/3 when unopened pot exists, else 2.
            bb = max(pot / 3.0, 2.0) if pot else 2.0
            if facing and to_call:
                size = max(to_call * 3.0, pot * 0.75)
            else:
                size = 2.5 * bb
            if 0 < stack <= size:
                return Advice("allin", stack, eq, conf,
                              reasons + ["sizing covers stack -> shove"], street)
            note = f"3-bet to {size:.0f} chips" if facing else f"open to {size:.1f} chips (~2.5bb)"
            return Advice(act, round(size, 2), eq, conf, reasons + [note], street)
        if act == "call":
            if to_call > 0 and pot + to_call > 0:
                odds = to_call / (pot + to_call)
                reasons.append(f"pot odds {odds:.1%} vs equity {eq:.1%}")
                if eq + 0.08 < odds:
                    return Advice("fold", 0.0, eq, 0.6,
                                  reasons + ["speculative hand, price too steep"], street)
            return Advice("call", round(to_call, 2), eq, 0.7,
                          reasons + ["playable hand — flat and see a flop"], street)
        return Advice("fold", 0.0, eq, 0.75, reasons + ["outside opening range"], street)

    # ---- postflop branch
    _made, category = evaluate_best(hero + board)
    tex = board_texture(board)
    reasons.append(f"made hand: {category}; texture wetness {tex['wetness']}/3"
                   + (" (flush possible)" if tex["flush_possible"] else ""))

    pot_odds = to_call / (pot + to_call) if pot + to_call > 0 else 0.0
    strong = eq >= 0.70
    medium = 0.45 <= eq < 0.70

    if to_call > 0:
        reasons.append(f"need {pot_odds:.1%} to call, have {eq:.1%}")
        if strong and eq >= pot_odds + 0.12:
            size = pot * (0.66 if tex["wetness"] >= 2 else 0.5)
            if stack > 0 and size >= stack * 0.9:
                return Advice("allin", stack, eq, 0.8,
                              reasons + ["value raise ~= stack -> shove"], street)
            why = "value raise; wet board -> larger size" if tex["wetness"] >= 2 else "value raise"
            return Advice("raise", round(size, 2), eq, 0.75, reasons + [why], street)
        if eq >= pot_odds:
            return Advice("call", round(to_call, 2), eq, 0.7,
                          reasons + ["equity covers the price"], street)
        return Advice("fold", 0.0, eq, 0.7, reasons + ["price too high for equity"], street)

    # no bet to face: check vs bet
    if strong:
        size = pot * (0.66 if tex["wetness"] >= 2 else 0.5)
        if stack > 0 and size >= stack:
            return Advice("allin", stack, eq, 0.8, reasons + ["bet would cover stack -> shove"], street)
        pct = f"{int(round(size / pot * 100))}% pot" if pot else "default sizing"
        return Advice("bet", round(size, 2), eq, 0.75, reasons + [f"value bet {pct}"], street)
    stab = round(pot * 0.5, 2)
    if stack > 0 and stab >= stack:
        stab = 0.0  # too shallow to stab meaningfully -> prefer check
    if medium:
        if pos in ("BTN", "CO") and tex["wetness"] <= 1 and stab:
            return Advice("bet", stab, eq, 0.55,
                          reasons + ["position + dry board -> half-pot stab"], street)
        return Advice("check", 0.0, eq, 0.6,
                      reasons + ["medium strength — pot control"], street)
    if pos in ("BTN", "CO") and tex["wetness"] == 0 and n_opp == 1 and not tex["paired"] and stab:
        return Advice("bet", stab, eq, 0.4,
                      reasons + ["dry board, heads-up, position — cheap bluff spot"], street)
    return Advice("check", 0.0, eq, 0.6, reasons + ["nothing to bet with — check"], street)


# ---------------------------------------------------------------- self test

def _selftest() -> None:
    """Numeric sanity checks; run `python3 -m poker_advisor.engine`."""
    t0 = time.time()
    aa = [parse_card("As"), parse_card("Ah")]
    trash = [parse_card("7c"), parse_card("2d")]
    eq = equity_vs_hand(aa, trash, iterations=1500)
    print(f"AA vs 72o equity: {eq:.3f} (expect ~0.88)")
    assert eq > 0.85, "AA vs 72o should dominate"

    assert preflop_action([parse_card("7c"), parse_card("2d")], "BTN") == "fold"
    assert preflop_action([parse_card("As"), parse_card("Ah")], "BTN") == "raise"
    assert preflop_action([parse_card("As"), parse_card("Ks")], "UTG") == "raise"
    assert preflop_action([parse_card("As"), parse_card("Kh")], "UTG", facing_raise=True) == "3bet"
    print("preflop table: BTN 72o=fold, BTN AA=raise, UTG AKs=raise, UTG AKo vs raise=3bet OK")

    royal = evaluate5(tuple(parse_card(x) for x in ["As", "Ks", "Qs", "Js", "Ts"]))
    quads = evaluate5(tuple(parse_card(x) for x in ["9c", "9d", "9h", "9s", "2c"]))
    wheel = evaluate5(tuple(parse_card(x) for x in ["As", "2d", "3c", "4h", "5s"]))
    assert royal > quads and (wheel >> 20) == 4 and (quads >> 20) == 7
    print(f"evaluator ordering OK (royal {royal}, quads {quads}, wheel straight {wheel})")

    class FakeState:
        hero_cards = [parse_card("As"), parse_card("Kd")]
        board_cards = [parse_card("Qh"), parse_card("Jh"), parse_card("2c")]
        pot = 100.0
        to_call = 50.0
        hero_stack = 900.0
        position = "BTN"
        num_players = 2
        facing_raise = True

    adv = get_advice(FakeState(), rng=random.Random(1))
    print(f"sample postflop advice: {adv.action} {adv.sizing} eq={adv.equity:.2f}")
    for r in adv.reasoning:
        print("  -", r)
    print(f"engine selftest passed in {time.time() - t0:.2f}s")


if __name__ == "__main__":
    _selftest()
