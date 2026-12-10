# GTO Pipeline — TexasSolver 离线批量求解管线

离线跑 [TexasSolver](https://github.com/bupticybee/TexasSolver)（console 分支）批量产出
NLH postflop GTO 策略数据，加上 preflop 静态参考表，打包成 APK 可查的数据集。
**本管线不修改任何游戏、不使用真实账号**——纯离线计算资产生产。

## 管线全景

```
┌──────────────────────────────────────────────────────────────────┐
│ GitHub Actions (.github/workflows/gto-solve.yml)                 │
│                                                                  │
│  job1 build-solver ──► git clone -b console + cmake + make       │
│       │                 产物 solver-install/ 缓存30天             │
│       ▼                                                          │
│  job2 solve (matrix shard 0..3) ──► python3 tools/solve_batch.py │
│       │                 每片: 读 spots.json → 生成输入脚本         │
│       │                 → console_solver -i input.txt            │
│       │                 → 解析 output_result.json                │
│       │                 → *.strategy.json.gz + manifest.json     │
│       ▼                                                          │
│  job3 package ──► 合并 shards + gen_preflop_tables.py            │
│                     → index.json → artifact「gto-dataset」        │
│                     → (可选) GitHub Release                      │
└──────────────────────────────────────────────────────────────────┘
         │
         ▼
   APK 查询层：index.json 入口 → preflop_tables.json / *.strategy.json.gz
```

## 文件清单

| 文件 | 作用 |
|---|---|
| `.github/workflows/gto-solve.yml` | CI 管线：编译→matrix批量→打包→release |
| `tools/gen_spots.py` | 生成 `spots.json`（16 个 flop archetype 决策点） |
| `tools/solve_batch.py` | 批量驱动：生成输入→调 solver→解析输出→gzip→断点续跑 |
| `tools/gen_preflop_tables.py` | 生成 169 手牌类×位置 preflop 静态参考表 |
| `tools/build_index.py` | 汇总产物生成 `index.json` |
| `tools/make_smoke_input.py` | CI 冒烟测试输入（1 次迭代秒级验证全链路） |
| `docs/EVIDENCE.md` | TexasSolver 接口调研的全部证据（原文/链接/实物） |
| `docs/SCHEMA.md` | 三类产出数据的格式定义 |

## 快速开始（本地或 CI）

```bash
# 1. 编译 solver（必须 console 分支！master 是 Qt GUI 工程没有 CMakeLists.txt）
git clone --depth 1 -b console https://github.com/bupticybee/TexasSolver.git
cd TexasSolver && mkdir build && cd build
cmake .. -DCMAKE_BUILD_TYPE=Release && make -j$(nproc) && make install
cd ../..

# 2. 生成决策点清单
python3 tools/gen_spots.py --out spots.json        # 16 个 flop archetype

# 3. dry-run 检查生成的输入脚本（不跑 solver）
python3 tools/solve_batch.py --spots spots.json \
    --solver TexasSolver/install/console_solver --dry-run --max-spots 1

# 4. 跑批量（断点续跑：中断后同一命令继续，已完成自动跳过）
python3 tools/solve_batch.py --spots spots.json \
    --solver TexasSolver/install/console_solver \
    --out out --work work --timeout-per-spot 2400

# 5. preflop 表 + 索引
python3 tools/gen_preflop_tables.py --out preflop_tables.json
python3 tools/build_index.py --dist out --shards out --out index.json
```

## 关键设计决策（证据驱动，详见 docs/EVIDENCE.md）

1. **clone `console` 分支，不是 master**：master 根目录没有 CMakeLists.txt（是 qmake GUI 工程）。
   官方 CI 也是这么跑的（`.github/workflows/cmake.yml` 原文证据）。
2. **preflop 不由 solver 产出**：`set_board` 只接受 3/4/5 张牌，空 board 直接 throw——
   TexasSolver 是 postflop solver。preflop 部分用静态参考表并明确标注，不假装解了 GTO preflop。
3. **dump_rounds=1 为默认**：每深一层产物体积 x36-48（chance 节点分支），flop-only gzip 后 1-5MB；
   要 turn 层把 workflow 输入 `dump_rounds` 改 2，artifact 体积 x40 左右。
4. **accuracy=1.0% 为 CI 默认**：benchmark 172s 是 6 线程 0.275%；2 vCPU 上 0.5% 估计 6-15 分钟/spot。
   第一次实跑后看 manifest 里的 `elapsed_sec` 实测值再调。
   注意解析耗时：实测在 aarch64 设备上解析 27.7MB 真实输出（dump_rounds=2 规模）花了 77 秒；
   CI x86 更快但 dump_rounds=2 的解析+gzip 时间不可忽略——这也是默认 1 的理由之一。
5. **断点续跑三件套**：spot 内容 sha1 指纹 + 每 spot 落盘 manifest + Actions cache 跨 run 恢复。
   指纹变了（改了 range/树配置）自动重算。
6. **健康检查防静默失败**：TexasSolver 对未知命令只打印不报错——驱动检查 stdout 必须含
   `<<<START SOLVING>>>` 且无 `command not recognized`，output_result.json 必须非空。

## 资源预算（免费 GitHub runner）

- 2 vCPU / 7GB RAM / 单 job 6h 上限 / public repo 不限分钟数（private 2000 分钟/月）
- 估计单 flop spot 6-15 分钟 → 16 个 archetype 分 4 片 ≈ 每片 25-60 分钟，远在 6h 内
- 内存 ~1.6GB/spot（样例规模），串行跑单片 4 个无压力
- **建议 public repo**（solver 本身 AGPL 开源，数据无敏感内容）

## 验证方法（尚未实跑，不假装已跑通）

本交付是管线本身，未在 CI 实际产出 GTO 数据。验证路径：

1. **语法/生成验证（已在本地做）**：gen_spots.py 产出 16 spot；solve_batch.py --dry-run
   生成的输入脚本与官方样例格式逐行一致
2. **冒烟验证（CI 第一次跑）**：build-solver job 的 smoke test + 单片跑 1 个 spot
   （`--max-spots 1`）确认端到端
3. **质量验证**：manifest 里 `final_exploitability_pct` ≤ 1.5 为 good；
   index.json 里 quality 字段自动分级
4. **耗时标定**：第一次跑完看 `elapsed_sec` 分布，校准 shard 数和 accuracy

## 许可注意

TexasSolver 是 AGPL-3.0。本管线只是**调用**它产数据：策略数据本身是数学事实不构成衍生作品，
但若把 solver 二进制打进 APK 分发，需遵守 AGPL（开源你的分发）。建议 APK 只带 JSON 数据文件。
