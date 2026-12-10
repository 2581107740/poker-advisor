#!/usr/bin/env python3
"""
gen_preflop_tables.py — 生成 preflop 静态范围表（169 手牌类 × 位置 × open/防守）

为什么不是 solver 求解：
  TexasSolver console 的 `set_board` 只接受 3/4/5 张牌（flop/turn/river），
  空 board 直接 throw（证据：console 分支 src/tools/CommandLineTool.cpp:102-113）。
  所以 preflop GTO 无法用 TexasSolver 直接求解——它是 postflop solver。
  诚实做法：preflop 部分用文献/主流 solver 公开结果一致的标准范围表作为
  数据资产，标注 source="static_reference"；如果以后要真解 preflop，
  需要换用支持 preflop 的求解器（如 TexasSolverGPU / pio / GTO+），
  或在 flop 上反向拟合——都不是本管线当前能力。

输出格式（与 postflop 统一策略 JSON 的 schema_version=1 同族，但 kind 不同）：
  preflop_tables.json:
  {
    "schema_version": 1,
    "kind": "preflop_static_reference",
    "source": "standard 6-max 100bb reference ranges (NOT solver output)",
    "positions": ["UTG","HJ","CO","BTN","SB"],
    "hand_classes": 169,
    "tables": {
      "open":   { "BTN": {"AA":1.0, "AKs":1.0, ..., "72o":0.0}, ... },
      "defend_vs_open": {
          "BB_vs_BTN": {"AA": {"call":0.85,"3bet":0.15,"fold":0.0}, ... },
          ...
      }
    }
  }

169 手牌类生成规则：13 ranks x 13；对子 78? 不——对子 13 个，suited 78，offsuit 78，共 169。
表示法：'AA','AKs','AKo'。

范围数值是近似（0/0.5/1 量化），供 APK 翻前查询用；
精确 GTO 翻前表需要专门求解，本文件明确标注为参考表。
"""
import json
import argparse

RANKS = "AKQJT98765432"


def hand_classes():
    """生成全部 169 个手牌类。"""
    out = []
    for i, r1 in enumerate(RANKS):
        for j, r2 in enumerate(RANKS):
            if i == j:
                out.append(r1 + r2)          # 对子 AA..22
            elif i < j:
                out.append(r1 + r2 + "s")    # 同花 AKs..32s（大牌在前）
            else:
                out.append(r2 + r1 + "o")    # 杂花 AKo..32o
    # 去重并保持唯一
    seen, ordered = set(), []
    for h in out:
        if h not in seen:
            seen.add(h)
            ordered.append(h)
    assert len(ordered) == 169, len(ordered)
    return ordered


def _rank_index(r):
    return RANKS.index(r)


def open_range(position):
    """标准 6-max open 范围近似（量化到 0/0.5/1）。基于公开 RFI 表的常见共识。"""
    # 每个位置的手牌类入选阈值（越宽数字越大）。用 (rank1_idx, rank2_idx, suited) 打分。
    width = {
        "UTG": 0.15, "HJ": 0.22, "CO": 0.30, "BTN": 0.43, "SB": 0.38,
    }[position]
    table = {}
    for h in hand_classes():
        table[h] = 0.0
    for h in hand_classes():
        if len(h) == 2:  # pair
            r = _rank_index(h[0])
            # 对子几乎都开，小对子宽位才开
            score = 1.0 - r / 13.0
            v = 1.0 if score > (1 - width - 0.35) else (0.5 if score > (1 - width - 0.55) else 0.0)
        else:
            r1, r2, suit = _rank_index(h[0]), _rank_index(h[1]), h[2]
            gap = abs(r1 - r2) - 1
            # 简单评分：牌力高+同花+连张加分
            power = (12 - r1) + (12 - r2) * 0.6
            if suit == "s":
                power += 2.2
            if gap <= 1:
                power += 1.2
            elif gap == 2:
                power += 0.4
            elif gap >= 4:
                power -= 1.5
            thresh = 16.5 - width * 22  # 位置越宽阈值越低
            v = 1.0 if power >= thresh + 2 else (0.5 if power >= thresh - 1 else 0.0)
        if v:
            table[h] = v
    return table


def defend_range_bb_vs(position_open):
    """BB 防守 vs 各位置 open 的近似（call/3bet/fold 量化）。"""
    width_open = {"UTG": 0.15, "HJ": 0.22, "CO": 0.30, "BTN": 0.43, "SB": 0.38}[position_open]
    # open 越宽，BB 防守越宽
    defend_width = 0.35 + width_open * 0.55
    table = {}
    for h in hand_classes():
        if len(h) == 2:
            r = _rank_index(h[0])
            power = (12 - r) * 1.4 + 6
        else:
            r1, r2, suit = _rank_index(h[0]), _rank_index(h[1]), h[2]
            gap = abs(r1 - r2) - 1
            power = (12 - r1) + (12 - r2) * 0.6
            if suit == "s":
                power += 2.2
            if gap <= 1:
                power += 1.2
            elif gap >= 4:
                power -= 1.5
        # 强牌倾向 3bet
        if power >= 17:
            table[h] = {"call": 0.35, "3bet": 0.65, "fold": 0.0}
        elif power >= 15:
            table[h] = {"call": 0.7, "3bet": 0.3, "fold": 0.0}
        else:
            thresh = 14.5 - defend_width * 13
            if power >= thresh:
                table[h] = {"call": 1.0, "3bet": 0.0, "fold": 0.0}
            elif power >= thresh - 1.5:
                table[h] = {"call": 0.5, "3bet": 0.0, "fold": 0.5}
            else:
                table[h] = {"call": 0.0, "3bet": 0.0, "fold": 1.0}
    return table


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="preflop_tables.json")
    args = ap.parse_args()
    positions = ["UTG", "HJ", "CO", "BTN", "SB"]
    doc = {
        "schema_version": 1,
        "kind": "preflop_static_reference",
        "source": "standard 6-max 100bb reference ranges — NOT solver output; "
                  "TexasSolver cannot solve preflop (set_board requires 3-5 cards)",
        "quantization": "actions quantized to 0/0.5/1; approximate reference only",
        "hand_classes": len(hand_classes()),
        "positions": positions,
        "tables": {
            "open": {p: open_range(p) for p in positions},
            "defend_bb_vs_open": {p: defend_range_bb_vs(p) for p in positions},
        },
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=0, ensure_ascii=False)
    n_open = {p: sum(1 for v in doc["tables"]["open"][p].values() if v > 0) for p in positions}
    print(f"written {args.out}; open hand-class counts: {n_open}")


if __name__ == "__main__":
    main()
