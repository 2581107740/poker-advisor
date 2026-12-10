# -*- coding: utf-8 -*-
"""
test_lookup.py — lookup.py 全链路验证（纯 stdlib unittest，python3 test_lookup.py 直跑）

覆盖：
  1. key 规范化：同构不变性、非同构区分、preflop 169 类、joint canon 的花色耦合
  2. hist 规范化与非法输入
  3. pot/spr 分桶
  4. 端到端：本地 HTTP 服务 + gzip shard -> solve 命中（含花色置换后的同构输入）
  5. 缓存：内存命中(不再走网络)、磁盘命中(冷内存)
  6. 未命中 -> None；offline 模式 -> None；fallback heuristic 输出合法
  7. 文件完整性：manifest sha256 校验 hosted shard 解压字节
"""
import gzip
import hashlib
import http.server
import itertools
import json
import os
import shutil
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lookup  # noqa: E402
from lookup import (canonicalize_joint, make_key, normalize_history,  # noqa: E402
                    spr_bucket, pot_bucket)

HOSTED = os.path.join(HERE, "hosted")
US = "\x1f"


def permute(cards, perm):
    return [c[0] + perm[c[1].lower()] for c in cards]


def install_http_stub(lk):
    """把 hosted/ 目录伪装成 HTTP 源：monkeypatch 客户端的 _http_get。

    原因：本沙箱/部分手机环境无 loopback 网络（Errno 99），无法起真实
    HTTPServer。传输层语义不变——走的仍是解压后的 bytes 流，与生产一致。
    联网/断网由 fail 开关模拟。
    """
    real_files = {}
    for fn in os.listdir(HOSTED):
        with open(os.path.join(HOSTED, fn), "rb") as f:
            real_files[fn] = f.read()
    state = {"fail": False, "hits": 0}

    def fake_get(url):
        if state["fail"]:
            return None
        name = url.rsplit("/", 1)[-1]
        data = real_files.get(name)
        if data is None:
            return None
        state["hits"] += 1
        lk.stats["net_fetch"] += 1
        # 模拟生产：_http_get 返回解压后字节
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        lk.stats["bytes"] += len(data)
        return data

    lk._http_get = fake_get
    return state


class HttpFixture(object):
    """兼容壳：保留 base_url 语义，实际传输由 install_http_stub 接管。"""

    def __init__(self):
        self.base_url = "stub://hosted"

    def close(self):
        pass


class TestCanon(unittest.TestCase):
    def test_suit_permutation_invariant(self):
        perm = {"c": "s", "d": "h", "h": "c", "s": "d"}
        hero, board = ["Ac", "5c"], ["Ah", "Kd", "2c", "7s"]
        a = canonicalize_joint(hero, board)
        b = canonicalize_joint(permute(hero, perm), permute(board, perm))
        self.assertEqual(a, b)

    def test_all_24_perms_invariant(self):
        hero, board = ["Qc", "Jc"], ["Tc", "9c", "3d", "2h", "As"]
        ref = canonicalize_joint(hero, board)
        for p in itertools.permutations("cdhs"):
            perm = dict(zip("cdhs", p))
            self.assertEqual(ref, canonicalize_joint(permute(hero, perm),
                                                     permute(board, perm)))

    def test_nonisomorphic_differ(self):
        # 单色面 vs 彩虹面必须不同
        mono = canonicalize_joint(["Ac", "5h"], ["Kc", "Qc", "2c"])
        rain = canonicalize_joint(["Ac", "5h"], ["Kc", "Qd", "2h"])
        self.assertNotEqual(mono, rain)

    def test_hero_suit_coupling_matters(self):
        # 同 board 单色面：hero 带 c 与不带 c 必须不同 key（joint canon 的意义）
        a = canonicalize_joint(["Ac", "5h"], ["Kc", "Qc", "2c"])
        b = canonicalize_joint(["Ad", "5h"], ["Kc", "Qc", "2c"])
        self.assertNotEqual(a, b)

    def test_preflop_169(self):
        cards = [r + s for r in "23456789TJQKA" for s in "cdhs"]
        classes = set()
        for combo in itertools.combinations(cards, 2):
            classes.add(canonicalize_joint(list(combo), []))
        self.assertEqual(len(classes), 169)

    def test_duplicate_cards_rejected(self):
        with self.assertRaises(ValueError):
            canonicalize_joint(["Ac", "Ac"], ["Kd"])
        with self.assertRaises(ValueError):
            canonicalize_joint(["Ac", "5c"], ["Ac", "Kd", "2h"])

    def test_bad_card_rejected(self):
        with self.assertRaises(ValueError):
            canonicalize_joint(["1c", "5c"], [])
        with self.assertRaises(ValueError):
            canonicalize_joint(["Acx", "5c"], [])


class TestHistAndBuckets(unittest.TestCase):
    def test_hist_normalize(self):
        self.assertEqual(normalize_history("R25;C;XX"), "r25;c;xx")
        self.assertEqual(normalize_history(""), "")
        with self.assertRaises(ValueError):
            normalize_history("r;c")       # r 缺尺寸
        with self.assertRaises(ValueError):
            normalize_history("z25")       # 非法字符

    def test_buckets(self):
        self.assertEqual(spr_bucket(0.3), "s0")
        self.assertEqual(spr_bucket(1.0), "s1")
        self.assertEqual(spr_bucket(6.9), "s4")   # 45/6.5
        self.assertEqual(spr_bucket(100), "s6")
        self.assertEqual(pot_bucket(1.5), "p0")
        self.assertEqual(pot_bucket(6.5), "p2")   # 6.5 是 p2 上界（含）
        self.assertEqual(pot_bucket(55), "p8")

    def test_key_stable(self):
        k1 = make_key(["Ac", "5c"], ["Ah", "Kd", "2c", "7s"], "IP",
                      "r25;c;xx", 6.5, 45.0, 2)
        k2 = make_key(["Ac", "5c"], ["Ah", "Kd", "2c", "7s"], "IP",
                      "r25;c;xx", 6.5, 45.0, 2)
        self.assertEqual(k1, k2)
        # street/board 不一致抛错
        with self.assertRaises(ValueError):
            make_key(["Ac", "5c"], ["Ah", "Kd", "2c"], "IP", "", 6, 45, 2)


class TestEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = HttpFixture()

    @classmethod
    def tearDownClass(cls):
        cls.fx.close()

    def _client(self, **kw):
        # hostfs cannot unlink; use one-shot unique dirs instead of shared cleanup
        if "cache_dir" not in kw:
            import time
            kw["cache_dir"] = os.path.join(
                HERE, ".tcache_%s_%d" % (self._testMethodName, int(time.time()*1000)))
        lk = lookup.GtoLookup(self.fx.base_url, **kw)
        self._stub = install_http_stub(lk)
        return lk

    def test_solve_hit_exact(self):
        lk = self._client()
        strat = lk.solve(["Ac", "5c"], ["Ah", "Kd", "2c", "7s"], "IP",
                         "r25;c;xx", 6.5, 45.0, 2)
        self.assertIsNotNone(strat, "应命中样例数据")
        self.assertAlmostEqual(sum(strat.values()), 1.0, places=2)
        self.assertIn("B75", strat)

    def test_solve_hit_permuted_input(self):
        """同构输入（花色置换）必须命中同一策略——这是 schema 的核心命题。"""
        lk = self._client()
        perm = {"c": "h", "d": "s", "h": "d", "s": "c"}
        hero = permute(["Ac", "5c"], perm)
        board = permute(["Ah", "Kd", "2c", "7s"], perm)
        strat = lk.solve(hero, board, "IP", "r25;c;xx", 6.5, 45.0, 2)
        self.assertIsNotNone(strat)
        self.assertIn("B75", strat)

    def test_preflop_and_other_streets(self):
        lk = self._client()
        s0 = lk.solve(["As", "Kh"], [], "IP", "", 1.5, 100.0, 0)
        self.assertIsNotNone(s0)
        s1 = lk.solve(["7h", "7d"], ["Jh", "7c", "2s"], "OOP", "r25;c", 5.5, 47.5, 1)
        self.assertIsNotNone(s1)
        s3 = lk.solve(["Qc", "Jc"], ["Tc", "9c", "3d", "2h", "As"], "IP",
                      "r25;c;b75;c;b75;c", 55.0, 120.0, 3)
        self.assertIsNotNone(s3)

    def test_cache_layers(self):
        import time
        cache2 = os.path.join(HERE, ".tcache_layers_%d" % int(time.time()*1000))
        try:
            lk = self._client(cache_dir=cache2)
            lk.solve(["Ac", "5c"], ["Ah", "Kd", "2c", "7s"], "IP",
                     "r25;c;xx", 6.5, 45.0, 2)
            n1 = lk.stats["net_fetch"]
            self.assertGreaterEqual(n1, 1)
            # 第二次同 shard 查询应内存命中，不再联网
            lk.solve(["7h", "7d"], ["Ah", "Kd", "2c", "7s"], "IP",
                     "r25;c;xx", 6.5, 45.0, 2)
            self.assertEqual(lk.stats["net_fetch"], n1, "内存缓存应阻止重复联网")
            self.assertGreaterEqual(lk.stats["mem_hit"], 1)
            # 磁盘缓存文件存在
            self.assertTrue(os.path.exists(os.path.join(cache2, "2--IP.json.gz")))
            # 新客户端冷内存：offline 模式靠磁盘缓存命中
            lk2 = lookup.GtoLookup("stub://unreachable", cache_dir=cache2,
                                   offline=True)
            strat = lk2.solve(["Ac", "5c"], ["Ah", "Kd", "2c", "7s"], "IP",
                              "r25;c;xx", 6.5, 45.0, 2)
            self.assertIsNotNone(strat, "offline+磁盘缓存应命中")
            self.assertGreaterEqual(lk2.stats["disk_hit"], 1)
        finally:
            pass  # hostfs has no unlink; one-shot dir, no cleanup

    def test_miss_returns_none(self):
        lk = self._client()
        # 不存在的决策点（合法输入但数据集中没有）
        strat = lk.solve(["2c", "3d"], ["Ah", "Kd", "2c", "7s"], "IP",
                         "r25;c;xx", 6.5, 45.0, 2)
        self.assertIsNone(strat)

    def test_offline_returns_none(self):
        import time
        empty_cache = os.path.join(HERE, ".tcache_empty_%d" % int(time.time()*1000))
        try:
            lk = lookup.GtoLookup(self.fx.base_url, cache_dir=empty_cache,
                                  offline=True)
            install_http_stub(lk)
            self.assertIsNone(
                lk.solve(["Ac", "5c"], ["Ah", "Kd", "2c", "7s"], "IP",
                         "r25;c;xx", 6.5, 45.0, 2))
        finally:
            pass

    def test_heuristic_fallback(self):
        lk = self._client()
        h = lk.heuristic_solve(["As", "Kh"], [], "IP", "", 1.5, 100.0, 0)
        self.assertAlmostEqual(sum(h.values()), 1.0, places=2)
        h2 = lk.heuristic_solve(["2c", "7d"], ["Ah", "Kd", "2c"], "IP",
                                "r25;c", 5.5, 47.5, 1)
        self.assertAlmostEqual(sum(h2.values()), 1.0, places=2)

    def test_manifest_integrity(self):
        """manifest 中的 sha256 必须与 hosted shard 解压字节一致。"""
        with open(os.path.join(HOSTED, "manifest.json"), "rb") as f:
            manifest = json.loads(f.read().decode("utf-8"))
        for sid, meta in manifest["shards"].items():
            with open(os.path.join(HOSTED, sid + ".json.gz"), "rb") as f:
                raw = gzip.decompress(f.read())
            self.assertEqual(hashlib.sha256(raw).hexdigest(), meta["sha256"],
                             sid + " sha256 不匹配")
            self.assertEqual(len(raw) and meta["count"] or 0,
                             json.loads(raw.decode("utf-8"))["count"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
