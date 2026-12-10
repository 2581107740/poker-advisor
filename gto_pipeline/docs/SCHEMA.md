# 统一策略数据格式 Schema v1

管线产出三类文件，全部为 JSON（postflop 产物 gzip 压缩）。

## 1. `*.strategy.json.gz` — postflop solver 输出（真 GTO 近似）

每个 spot 一个文件，由 `solve_batch.py` 从 TexasSolver 原始 `output_result.json` 裁剪转换：

```json
{
  "schema_version": 1,
  "spot_id": "flop__dryhigh__Kh7d2c",
  "solver": "TexasSolver",
  "solver_branch": "console",
  "generated_by": "solve_batch.py 0.1.0",
  "board": "Kh,7d,2c",
  "street": "flop",
  "pot": 20,
  "effective_stack": 190,
  "node_count": 57,
  "nodes": [
    {
      "path": "root",
      "player": 0,
      "actions": ["CHECK", "BET 6.6", "BET 15.0"],
      "combos": {
        "ThTc": [0.9974, 0.00259, 0.0],
        "AsAh": [1.0, 0.0, 0.0]
      }
    },
    {
      "path": "root/CHECK/BET 6.6",
      "player": 1,
      "actions": ["CALL", "FOLD", "RAISE 19.8"],
      "combos": { "...": [0.5, 0.3, 0.2] }
    }
  ]
}
```

字段语义：

- `player`: 0 = OOP（翻前防守方/翻后先行动），1 = IP
- `path`: 从根节点到该决策点的动作序列，`/` 分隔；`deal:Xh` 表示 chance 节点发牌
- `combos[combo]`: 精确两张牌（`ThTc`，rank大写+花色小写）在该节点的动作概率数组，
  **顺序与 actions 严格对齐**，浮点保留 5 位，和 ≈ 1
- 树深度由 spot 的 `dump_rounds` 决定：1 = 只有 flop 层，2 = 含 turn 分支

裁剪说明：原始输出含全部重复中间结构，单文件 27MB+；统一格式只保留
「路径 + 玩家 + 动作 + 每 combo 概率」，gzip 后典型 1-5MB（dump_rounds=1）。

## 2. `preflop_tables.json` — preflop 静态参考表（非 solver 输出！）

```json
{
  "schema_version": 1,
  "kind": "preflop_static_reference",
  "source": "standard 6-max 100bb reference ranges — NOT solver output",
  "hand_classes": 169,
  "positions": ["UTG", "HJ", "CO", "BTN", "SB"],
  "tables": {
    "open": {
      "BTN": {"AA": 1.0, "AKs": 1.0, "72o": 0.0, "...": 0.5}
    },
    "defend_bb_vs_open": {
      "BTN": {"AA": {"call": 0.35, "3bet": 0.65, "fold": 0.0}}
    }
  }
}
```

- 169 手牌类：13 对子 `AA..22` + 78 同花 `AKs..32s` + 78 杂花 `AKo..32o`
- open 表值是频率量化 0/0.5/1
- defend 表是 call/3bet/fold 概率分解
- **诚实标注**：这是参考范围表，不是 GTO 求解结果。TexasSolver 结构上不能解
  preflop（`set_board` 要求 3-5 张牌，证据见 EVIDENCE.md 第 8 节）

## 3. `index.json` — 数据集索引（APK 查询入口）

```json
{
  "schema_version": 1,
  "kind": "gto_dataset_index",
  "preflop": {"file": "preflop_tables.json", "kind": "preflop_static_reference"},
  "postflop": [
    {
      "spot_id": "flop__dryhigh__Kh7d2c",
      "state": "done",
      "board": "Kh,7d,2c",
      "street": "flop",
      "node_count": 57,
      "file": "flop__dryhigh__Kh7d2c.strategy.json.gz",
      "file_bytes": 1830000,
      "exploitability_pct": 0.83,
      "quality": "good"
    },
    {"spot_id": "flop__mono__Ah9h4h", "state": "timeout", "error": "超过 2400s 被杀"}
  ],
  "stats": {"spots_done": 15, "spots_total": 16}
}
```

质量分级：`exploitability ≤ 1.5%` → good；`≤ 3%` → rough；更高 → poor。

## APK 查询路径建议

1. 翻前：直接查 `preflop_tables.json`（open / defend_bb_vs_open）
2. 翻后：把实际 board 纹理映射到最近 archetype（干高/湿低/对子/A高/同花面…），
   读对应 `*.strategy.json.gz` 根节点策略；要查具体行动线按 `path` 逐层下钻
3. 具体手牌 `AhKd` → 在 `combos` 里直接命中；手牌类查询（如 `AKo`）需展开 12 个 combo 取加权平均
