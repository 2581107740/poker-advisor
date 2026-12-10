#!/usr/bin/env python3
"""
gen_spots.py — 生成 spots.json（决策点清单）

两部分：
A) postflop 求解 spot：flop archetype 板面 × SRP（single raised pot）场景，
   这些是真正喂给 TexasSolver 的任务。板面选择覆盖经典纹理分类：
   干高板 / 湿低板 / 对子面 / A高 / K高 / 低连接 / 同花面(monotone) / 两花(two-tone) 等。

B) preflop 表：TexasSolver 的 set_board 只接受 3/4/5 张牌（源码证据：
   CommandLineTool.cpp 中 board_str_arr.size() 非 3/4/5 直接 throw），
   **无法直接求解 preflop**。因此 preflop 部分是静态范围表数据资产，
   由 gen_preflop_tables.py 独立产出，不进 solver 求解队列。
   spots.json 里只放 postflop spot；preflop 表是另一份数据文件。

板面代表牌面（rank 大写 + 花色小写 hsdc）按标准 GTO 练习常用 archetype 选取，
每个 archetype 一张代表性 board，isomorphism 开启时同花构型等价。

用法：
  python3 gen_spots.py --out spots.json
"""
import argparse
import json

# ---------------------------------------------------------------------------
# 范围预设（6-max 100bb 典型 SRP 场景的合理近似，权重 1=全量）
# 这些是 solver 输入的先验范围，不是 GTO 输出；后续可用更精细版本替换。
# 记号：AA=对子, AKs=同花, AKo=杂花, AK=全部, 后缀 :0.x = 权重
# ---------------------------------------------------------------------------

# BTN 开池范围（约 42%），call 3bet 或 open 后打 SRP 的 IP 范围近似
RANGE_BTN_OPEN = (
    "AA,KK,QQ,JJ,TT,99,88,77,66,55,44,33,22,"
    "AK,AQ,AJ,AT,A9s,A8s,A7s,A6s,A5s,A4s,A3s,A2s,"
    "A9o:0.5,A8o:0.5,A7o:0.5,A5o,"
    "KQ,KJ,KT,K9s,K8s,K7s,K6s,K5s,K4s,K3s,K2s,K9o:0.5,KTo:0.5,"
    "QJ,QT,Q9s,Q8s,Q7s,Q6s,Q5s,Q4s,QJo:0.5,QTo:0.5,"
    "JT,J9,J8s,J7s,J6s,J9o:0.5,"
    "T9,T8s,T7s,T6s,T9o:0.5,"
    "98,97s,96s,"
    "87,86s,85s,"
    "76,75s,"
    "65,64s,"
    "54"
)

# BB 防守 BTN 的范围（call open，约 55-60% 的较宽防守近似；已剔除 3bet 主力大牌的权重简化版）
RANGE_BB_DEFEND = (
    "AA:0.3,KK:0.3,QQ:0.4,JJ:0.5,TT:0.6,99,88,77,66,55,44,33,22,"
    "AKo:0.5,AQo:0.7,AJo:0.8,ATo,A9o,A8o,A7o,A6o,A5o,A4o,A3o,A2o,"
    "AKs:0.6,AQs,AJ,AT,A9,A8,A7,A6,A5,A4,A3,A2,"
    "KQo,KJo,KTo,K9o,K8o,K7o:0.5,K6o:0.5,K5o:0.5,"
    "KQ,KJ,KT,K9,K8,K7,K6,K5,K4,K3,K2,"
    "QJo,QTo,Q9o,Q8o:0.5,Q7o:0.5,"
    "QJ,QT,Q9,Q8,Q7,Q6,Q5,Q4,Q3,Q2,"
    "JTo,J9o,J8o,J7o:0.5,"
    "JT,J9,J8,J7,J6,J5,J4,J3,J2,"
    "T9o,T8o,T7o:0.5,T9,T8,T7,T6,"
    "98o,97o,98,97,96,87o,87,86,85,76o,76,75,65o,65,64,54o,54,53,43"
)

# 更紧的 UTG vs BB 场景（可选第二套）
RANGE_UTG_OPEN = (
    "AA,KK,QQ,JJ,TT,99,88,77:0.5,66:0.5,55:0.5,"
    "AK,AQ,AJ,ATs,A5s,A4s,A3s:0.5,A2s:0.5,ATo:0.5,"
    "KQ,KJs,KTs,KQo:0.5,"
    "QJs,QTs,JTs,J9s,T9s,T8s:0.5,98s,98o:0.5,87s,76s:0.5,65s:0.5,54s:0.5"
)
RANGE_BB_VS_UTG = (
    "AA:0.5,KK:0.5,QQ,JJ,TT,99,88,77,66,55,44,33,22,"
    "AK,AQ,AJs,AJo:0.5,ATs,ATo:0.5,A9s,A8s,A7s,A6s,A5s,A4s,A3s,A2s,"
    "KQs,KQo:0.5,KJs,KTs,K9s,K8s:0.5,"
    "QJs,QTs,Q9s,JTs,J9s,J8s:0.5,T9s,T8s,98s,87s,76s,65s,54s"
)


def _srp_bet_sizes():
    """标准 SRP 树：flop/turn 1/3+2/3 池，river 加 allin。
    树越小求解越快——CI 2vCPU 上控制在精度和时间的平衡。
    bet/raise 数字是底池百分比（证据：GameTree.cpp bets_ratios 除 100）。"""
    sizes = []
    for player in ("oop", "ip"):
        for street in ("flop", "turn"):
            sizes.append({"player": player, "street": street, "type": "bet", "sizes": [33, 75]})
            sizes.append({"player": player, "street": street, "type": "raise", "sizes": [60]})
            sizes.append({"player": player, "street": street, "type": "allin"})
        sizes.append({"player": player, "street": "river", "type": "bet", "sizes": [33, 75]})
        sizes.append({"player": player, "street": "river", "type": "raise", "sizes": [75]})
        sizes.append({"player": player, "street": "river", "type": "allin"})
    return sizes


# flop archetype 清单：(id后缀, board, 分类, 说明)
FLOP_ARCHETYPES = [
    # 干高板（一张高牌+两张低杂牌，无花无顺）
    ("dryhigh__Kh7d2c", "Kh,7d,2c", "dry_high", "K高彩虹干板"),
    ("dryhigh__Qh7c2d", "Qh,7c,2d", "dry_high", "Q高彩虹干板"),
    # A高板
    ("ahigh__Ah8c3d",  "Ah,8c,3d", "ace_high", "A高干板"),
    ("ahigh__Ah9h4c",  "Ah,9h,4c", "ace_high_twotone", "A高两花"),
    # K高湿板
    ("khigh__Kh9c6c",  "Kh,9c,6c", "king_high_twotone", "K高两花带连"),
    ("khigh__KdTh5h",  "Kd,Th,5h", "king_high_twotone", "KT5两花"),
    # 湿低板 / 低连接
    ("wetlow__9h8h6d", "9h,8h,6d", "wet_low_connected", "986两花强连接"),
    ("wetlow__8c7c5h", "8c,7c,5h", "wet_low_connected", "875两花强连接"),
    ("lowconn__7h6h5c","7h,6h,5c", "low_connected_monotoneish", "765两花极湿"),
    ("lowconn__6d5c4h","6d,5c,4h", "low_connected", "654彩虹顺面"),
    # 对子面
    ("paired__KK7h2d", "Kh,Kd,7c", "paired_high", "对K面"),
    ("paired__88Ah3c", "8h,8d,Ac", "paired_low_ace", "对8带A"),
    ("paired__TT5h5c", "Th,Td,5c", "paired_mid", "对T面"),
    # 同花面（monotone）
    ("mono__Ah9h4h",   "Ah,9h,4h", "monotone", "A高单花面"),
    ("mono__Jh7h3h",   "Jh,7h,3h", "monotone", "J高单花面"),
    # 中连胜负面
    ("midconn__QhJh9c","Qh,Jh,9c", "broadway_wet", "QJ9两花高连接"),
]


def make_spots(accuracy=1.0, dump_rounds=1, thread_num=2):
    spots = []
    for suffix, board, category, desc in FLOP_ARCHETYPES:
        spots.append({
            "id": f"flop__{suffix}",
            "street": "flop",
            "category": category,
            "desc": desc,
            "scenario": "SRP BTN(ip) vs BB(oop), 100bb",
            "board": board.replace(" ", ""),
            "pot": 20,                # 2.5bb open + call + blinds ~ 5.5-6.5bb，取整 pot=20 筹码单位（单位任意，内部一致即可）
            "effective_stack": 190,   # 剩余有效筹码
            "range_ip": RANGE_BTN_OPEN,
            "range_oop": RANGE_BB_DEFEND,
            "bet_sizes": _srp_bet_sizes(),
            "allin_threshold": 0.67,
            "thread_num": thread_num,  # 免费 runner 只有 2 vCPU
            "accuracy": accuracy,      # CI 时间预算内放宽到 1% pot；本地可调到 0.5
            "max_iteration": 200,
            "print_interval": 20,
            "use_isomorphism": 1,
            "dump_rounds": dump_rounds,  # 1=只 flop 层；2=+turn（体积x36-48）
        })
    return spots


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="spots.json")
    ap.add_argument("--accuracy", type=float, default=1.0)
    ap.add_argument("--dump-rounds", type=int, default=1)
    ap.add_argument("--threads", type=int, default=2)
    args = ap.parse_args()
    doc = {
        "schema_version": 1,
        "kind": "texassolver_postflop_spots",
        "note": (
            "preflop 不在此文件：TexasSolver set_board 要求 3/4/5 张牌，"
            "无法解 preflop；preflop 静态范围表由 gen_preflop_tables.py 产出。"
        ),
        "spots": make_spots(accuracy=args.accuracy, dump_rounds=args.dump_rounds,
                            thread_num=args.threads),
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, ensure_ascii=False)
    print(f"written {args.out}: {len(doc['spots'])} postflop spots")


if __name__ == "__main__":
    main()
