#!/usr/bin/env python3
"""make_smoke_input.py — 生成 solver 冒烟测试输入（1 次迭代，秒级完成）。

为什么单独一个脚本：GitHub Actions YAML 块标量里嵌 heredoc 的缩进规则容易踩坑，
脚本化最稳。smoke 验证的是全链路：二进制启动 → 52MB 字典加载 → 建树 → 求解 → dump。
"""
import sys

LINES = [
    "set_pot 50",
    "set_effective_stack 200",
    "set_board Qs,Jh,2h",
    "set_range_ip AA,KK,QQ,JJ",
    "set_range_oop QQ,JJ,TT,99",
    "set_bet_sizes oop,flop,bet,50",
    "set_bet_sizes ip,flop,bet,50",
    "set_bet_sizes oop,flop,allin",
    "set_bet_sizes ip,flop,allin",
    "set_allin_threshold 0.67",
    "build_tree",
    "set_thread_num 2",
    "set_accuracy 0.1",
    "set_max_iteration 1",
    "set_print_interval 1",
    "set_use_isomorphism 1",
    "start_solve",
    "set_dump_rounds 1",
    "dump_result smoke_out.json",
]

out = sys.argv[1] if len(sys.argv) > 1 else "smoke_input.txt"
with open(out, "w", encoding="utf-8") as fh:
    fh.write("\n".join(LINES) + "\n")
print(f"smoke input written: {out}")
