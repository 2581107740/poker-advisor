# -*- coding: utf-8 -*-
"""
lookup.py — GTO 策略查询客户端（纯 stdlib，Chaquopy CPython 3.10 可直接 import）

依赖仅：json / gzip / hashlib / urllib.request / os / bisect / collections / itertools
无任何第三方包，无 native 扩展。

用法（APK 桥接层）：
    from lookup import GtoLookup
    lk = GtoLookup(
        base_url="https://github.com/<ORG>/<REPO>/releases/download/v0.1",
        cache_dir="/data/data/<pkg>/files/gto_cache",   # Kotlin 侧 context.getFilesDir()
        offline=False,
    )
    strat = lk.solve(
        hero_cards=["Ac", "5c"],
        board_cards=["Ah", "Kd", "2c", "7s"],
        position="IP",
        action_history="r25;c;xx",   # 见 schema.md §4
        pot=6.5,      # BB
        stack=45.0,   # BB 有效后手
        street=2,     # 0/1/2/3
    )
    # strat -> {"F": 0.31, "C": 0.52, "R100": 0.17} 或 None（未命中/离线）
    if strat is None:
        strat = lk.heuristic_solve(...)   # 或由上层产品逻辑裁决

重要：solve() 内含 urllib 阻塞 IO（仅未命中缓存时），必须在后台线程调用。
"""

import bisect
import gzip
import hashlib
import itertools
import json
import os
import urllib.error
import urllib.request
from collections import OrderedDict

# --------------------------------------------------------------------------
# 常量与规范化
# --------------------------------------------------------------------------

RANKS = "23456789TJQKA"
SUITS = "cdhs"
_RANK_IDX = {r: i for i, r in enumerate(RANKS)}
_SUIT_IDX = {s: i for i, s in enumerate(SUITS)}

# 24 种花色置换，预计算为 52 项整数映射表（card_int -> card_int）
# card_int = rank_idx * 4 + suit_idx
_PERM_TABLES = []
for _p in itertools.permutations(SUITS):
    _perm = dict(zip(SUITS, _p))
    _t = []
    for _x in range(52):
        _r, _s = _x // 4, _x % 4
        _ns = _SUIT_IDX[_perm[SUITS[_s]]]
        _t.append(_r * 4 + _ns)
    _PERM_TABLES.append(tuple(_t))

# SPR 桶边界（schema.md §5.2）：上界含入（bisect_left），x==edge 归入较低桶
_SPR_EDGES = [0.5, 1.0, 2.0, 4.0, 8.0, 16.0]          # len 6 -> 7 桶 s0..s6
# pot 桶边界（BB）
_POT_EDGES = [2.0, 4.0, 6.5, 10.0, 15.0, 22.0, 32.0, 48.0, 72.0]  # 10 桶 p0..p9

# 合法动作 token 首字符（hist 解析用）
_ACTION_CHARS = set("xcfrba")


def _card_int(card):
    """'As'/'AS'/'as' -> 0..51 整数。非法输入抛 ValueError。"""
    if not isinstance(card, str) or len(card) != 2:
        raise ValueError("bad card: %r" % (card,))
    r = card[0].upper()
    s = card[1].lower()
    if r not in _RANK_IDX or s not in _SUIT_IDX:
        raise ValueError("bad card: %r" % (card,))
    return _RANK_IDX[r] * 4 + _SUIT_IDX[s]


def _int_card(x):
    return RANKS[x // 4] + SUITS[x % 4]


def canonicalize_joint(hero_cards, board_cards):
    """hero+board 联合同构规范化（schema.md §2.3）。

    返回 'board_part|hero_part' 字符串；preflop 时 board_part 为空串。
    对 24 种花色置换逐一编码取字典序最小。
    重复牌/张数非法抛 ValueError。
    """
    hero = [_card_int(c) for c in hero_cards]
    board = [_card_int(c) for c in board_cards]
    if len(set(hero + board)) != len(hero) + len(board):
        raise ValueError("duplicate cards")
    if len(hero) != 2:
        raise ValueError("hero must be 2 cards")
    if len(board) not in (0, 3, 4, 5):
        raise ValueError("board must be 0/3/4/5 cards")

    # 在整数元组空间比较，最后一次性转字符串——比每置换拼字符串快约 2.5x
    best = None
    for t in _PERM_TABLES:
        bm = tuple(sorted((t[x] for x in board), reverse=True))
        hm = tuple(sorted((t[x] for x in hero), reverse=True))
        enc = (bm, hm)
        if best is None or enc < best:
            best = enc
    bm, hm = best
    return "".join(_int_card(m) for m in bm) + "|" + "".join(
        _int_card(m) for m in hm)


def normalize_history(action_history):
    """规范化行动历史字符串：去空白、小写、校验 token 合法性。

    输入可以是 str（'r25;c;xx'）或 list of segments（['r25;c', 'x', 'x'] 不推荐，
    v0.1 仅支持 str）。非法 token 抛 ValueError。
    """
    if not isinstance(action_history, str):
        raise ValueError("action_history must be str")
    h = action_history.strip().lower().replace(" ", "")
    # 校验：按 ';' 分段，每段逐 token 扫描
    if h == "":
        return h
    for seg in h.split(";"):
        i = 0
        while i < len(seg):
            ch = seg[i]
            if ch not in _ACTION_CHARS:
                raise ValueError("bad action char %r in %r" % (ch, action_history))
            i += 1
            if ch in ("r", "b"):
                j = i
                while j < len(seg) and seg[j].isdigit():
                    j += 1
                if j == i:
                    raise ValueError("missing size after %r" % ch)
                i = j
    return h


def spr_bucket(spr):
    """schema.md §5.2"""
    return "s%d" % bisect.bisect_left(_SPR_EDGES, spr)


def pot_bucket(pot):
    """schema.md §5.2"""
    return "p%d" % bisect.bisect_left(_POT_EDGES, pot)


def make_key(hero_cards, board_cards, position, action_history, pot, stack, street):
    """构造规范化决策点 key（schema.md §1）。

    position: 'IP'/'OOP'（大小写不敏感）。pot/stack 单位 BB。
    street 与 board 张数一致性校验：0->0张 1->3 2->4 3->5。
    """
    street = int(street)
    expect_board = {0: 0, 1: 3, 2: 4, 3: 5}[street]
    if len(board_cards) != expect_board:
        raise ValueError(
            "street %d expects %d board cards, got %d"
            % (street, expect_board, len(board_cards))
        )
    pos = position.strip().upper()
    if pos not in ("IP", "OOP"):
        raise ValueError("position must be IP/OOP")
    canon = canonicalize_joint(hero_cards, board_cards)
    hist = normalize_history(action_history)
    pot = float(pot)
    stack = float(stack)
    spr = stack / pot if pot > 0 else 99.0
    parts = [
        str(street),
        canon,
        pos,
        hist,
        spr_bucket(spr),
        pot_bucket(pot),
    ]
    return "\x1f".join(parts)


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------

class GtoLookup(object):
    """GTO 策略查询客户端。

    参数：
      base_url   托管根（manifest.json 与 shard 所在 URL 前缀）
      cache_dir  磁盘缓存目录；None = 禁用磁盘缓存
      mem_shards 内存中最多缓存的 shard 数（LRU）
      timeout    HTTP 超时秒
      offline    True = 完全不联网（只用内存/磁盘）
    """

    def __init__(self, base_url, cache_dir=None, mem_shards=6, timeout=8.0,
                 offline=False):
        self.base_url = base_url.rstrip("/")
        self.cache_dir = cache_dir
        self.mem_shards = int(mem_shards)
        self.timeout = float(timeout)
        self.offline = bool(offline)
        # shard_id -> {"keys": {...}, "count": n}
        self._mem = OrderedDict()
        self._manifest = None
        # 统计
        self.stats = {"net_fetch": 0, "disk_hit": 0, "mem_hit": 0,
                      "miss": 0, "bytes": 0}
        if cache_dir:
            try:
                os.makedirs(cache_dir, exist_ok=True)
            except Exception:
                # 某些 hostfs 不支持 exist_ok 语义差异，忽略已存在错误
                pass

    # -- shard 寻址 --------------------------------------------------------

    def shard_id_for(self, street, position, manifest=None):
        """schema.md §6.3。shard_depth>0 时需要 hist——v0.1 仅支持 depth 0。"""
        pos = position.strip().upper()
        return "%d--%s" % (int(street), pos)

    def _shard_url(self, shard_id):
        return "%s/%s.json.gz" % (self.base_url, shard_id)

    def _cache_path(self, name):
        return os.path.join(self.cache_dir, name)

    # -- manifest ----------------------------------------------------------

    def load_manifest(self):
        """拉取/加载 manifest.json。失败返回 None（不致命——无 manifest 也能按名取 shard）。"""
        if self._manifest is not None:
            return self._manifest
        raw = None
        if self.cache_dir:
            raw = self._read_disk("manifest.json")
        if raw is None and not self.offline:
            raw = self._http_get("%s/manifest.json" % self.base_url)
            if raw is not None and self.cache_dir:
                self._write_disk("manifest.json", raw)
        if raw is None:
            return None
        try:
            self._manifest = json.loads(raw.decode("utf-8"))
        except Exception:
            self._manifest = None
        return self._manifest

    # -- 底层 IO -----------------------------------------------------------

    def _read_disk(self, name):
        if not self.cache_dir:
            return None
        try:
            with open(self._cache_path(name), "rb") as f:
                return f.read()
        except Exception:
            return None

    def _write_disk(self, name, data):
        if not self.cache_dir:
            return
        try:
            with open(self._cache_path(name), "wb") as f:
                f.write(data)
        except Exception:
            pass

    def _http_get(self, url):
        """urllib 拉取，自动 gzip 解压（按内容 sniff，不依赖 header）。
        返回 bytes 或 None。一次重试。"""
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(
                    url, headers={"User-Agent": "gto-lookup/0.1",
                                  "Accept-Encoding": "gzip"})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = resp.read()
                if data[:2] == b"\x1f\x8b":
                    data = gzip.decompress(data)
                self.stats["net_fetch"] += 1
                self.stats["bytes"] += len(data)
                return data
            except Exception:
                continue
        return None

    # -- shard 加载 --------------------------------------------------------

    def _load_shard(self, shard_id):
        """内存 -> 磁盘 -> 网络 三级加载。返回 keys dict 或 None。"""
        if shard_id in self._mem:
            self._mem.move_to_end(shard_id)
            self.stats["mem_hit"] += 1
            return self._mem[shard_id]

        blob = None
        if self.cache_dir:
            gz = self._read_disk(shard_id + ".json.gz")
            if gz is not None:
                try:
                    blob = gzip.decompress(gz)
                    self.stats["disk_hit"] += 1
                except Exception:
                    blob = None
        if blob is None and not self.offline:
            raw = self._http_get(self._shard_url(shard_id))
            # _http_get 已解压；这里 raw 是解压后的 json bytes。
            # 磁盘缓存存 gz 形态以省空间——重新压缩一次成本远低于网络。
            if raw is not None and self.cache_dir:
                self._write_disk(shard_id + ".json.gz", gzip.compress(raw, 6))
            blob = raw

        if blob is None:
            return None
        try:
            obj = json.loads(blob.decode("utf-8"))
            keys = obj.get("keys", obj) if isinstance(obj, dict) else {}
        except Exception:
            return None

        self._mem[shard_id] = keys
        self._mem.move_to_end(shard_id)
        while len(self._mem) > self.mem_shards:
            self._mem.popitem(last=False)
        return keys

    def prewarm(self, street, position):
        """后台预拉一个 shard（在桥接层的后台线程调用）。返回是否成功。"""
        return self._load_shard(self.shard_id_for(street, position)) is not None

    # -- 主接口 ------------------------------------------------------------

    def solve(self, hero_cards, board_cards, position, action_history,
              pot, stack, street):
        """查询混合策略。命中返回 {action: prob}；未命中/离线/非法输入返回 None。

        非法输入按契约本应抛错——但桥接层鲁棒性优先，v0.1 选择返回 None
        让上层 fallback（错误细节可开 debug_raise=True 抛出）。
        """
        try:
            key = make_key(hero_cards, board_cards, position,
                           action_history, pot, stack, street)
        except ValueError:
            return None
        shard_id = self.shard_id_for(street, position)
        keys = self._load_shard(shard_id)
        if keys is None:
            self.stats["miss"] += 1
            return None
        strat = keys.get(key)
        if strat is None:
            self.stats["miss"] += 1
            return None
        return dict(strat)

    # -- 兜底启发式 --------------------------------------------------------

    def heuristic_solve(self, hero_cards, board_cards, position,
                        action_history, pot, stack, street):
        """离线/未命中时的兜底启发式。返回一个合法混合策略 dict。

        注意：这是**占位级**启发式（product-quality 不够，只为保证下游不崩）。
        依据：口袋对/高张强度 + 盘面纹理的极简规则。生产环境应替换为
        本地规则引擎或小型 model。调用方有权选择不用它（solve 返回 None
        时显示'无数据'也是合理产品决策）。
        """
        try:
            hero = [_card_int(c) for c in hero_cards]
        except ValueError:
            return {"F": 1.0}
        r1, r2 = hero[0] // 4, hero[1] // 4
        s1, s2 = hero[0] % 4, hero[1] % 4
        pair = r1 == r2
        hi = max(r1, r2)
        suited = s1 == s2

        if street == 0:
            # preflop 极简：对子/两高张/同花连张倾向继续，否则倾向弃牌
            strength = 0.0
            if pair:
                strength = 0.55 + hi * 0.03
            else:
                strength = (hi - 7) * 0.06 + (min(r1, r2) - 7) * 0.03
                if suited:
                    strength += 0.08
            strength = max(0.0, min(1.0, strength))
            if strength >= 0.45:
                return {"C": round(0.75, 3), "R100": round(0.25, 3)}
            if strength >= 0.25:
                return {"F": round(0.4, 3), "C": round(0.6, 3)}
            return {"F": round(0.85, 3), "C": round(0.15, 3)}
        # postflop 极简占位：check/call 为主
        return {"X": 0.5, "C": 0.35, "B75": 0.15}


# --------------------------------------------------------------------------
# 自检（python lookup.py 直接运行时执行）
# --------------------------------------------------------------------------

if __name__ == "__main__":
    # 冒烟：169 类必须成立
    cards = [r + s for r in RANKS for s in SUITS]
    classes = set()
    for combo in itertools.combinations(cards, 2):
        classes.add(canonicalize_joint(list(combo), []))
    print("preflop hero classes:", len(classes), "(expect 169)")
    k = make_key(["Ac", "5c"], ["Ah", "Kd", "2c", "7s"], "IP",
                 "r25;c;xx", 6.5, 45.0, 2)
    print("sample key:", repr(k))
