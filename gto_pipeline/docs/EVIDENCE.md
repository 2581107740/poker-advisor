# TexasSolver 调研证据档案

所有结论都有仓库原文 / release 实物 / 本机已下载文件佐证。调研时间 2026-12-10，
证据原件存于工作区 `texassolver_research/`（`console__*` 文件）和
`texassolver_release_probe2/`（官方 v0.2.0 Linux zip 实物）。

## 1. 仓库与分支结构（决定性事实）

- 仓库：<https://github.com/bupticybee/TexasSolver>，2638 星，AGPL-3.0
- **默认 `master` 分支是 Qt GUI 工程**（`TexasSolverGui.pro`，qmake），根目录**没有 CMakeLists.txt**
- **`console` 分支才是命令行 CMake 工程**（根 CMakeLists.txt + `src/console.cpp`）
- 分支列表实查（GitHub API）：`console, dev, dev1, gui, iso, master, mccfr_test, partly_sparse, sparse, speedup`
- 证据：`texassolver_research/console__CMakeLists.txt`、`console__src__console.cpp`

## 2. 编译方式（cmake，非 qmake——GUI 才是 qmake）

console 分支根 `CMakeLists.txt` 原文要点：

```cmake
cmake_minimum_required(VERSION 3.15)
set(CMAKE_CXX_STANDARD 17)
FIND_PACKAGE(OpenMP REQUIRED)
add_subdirectory(ext/googletest/googletest)
add_subdirectory(ext/fmt/)
add_subdirectory(ext/pybind11)
add_library(TexasSolver ${lib_src})
add_executable(console_solver src/console.cpp)
target_link_libraries(console_solver TexasSolver)
```

- 依赖全部 vendored 在 `ext/`（fmt/googletest/pybind11 真实文件入库，**不是 submodule**，无需 `--recursive`）
- 无 Qt、无 Boost、无 Python 依赖（CMakeLists 中全部注释掉了）
- 构建命令（README console 分支原文）：

```bash
mkdir build && cd build
cmake ..
make install
cd ../install
./console_solver -i resources/text/commandline_sample_input.txt
```

- **官方自己就在 GitHub Actions 上编译+跑通**：`console` 分支 `.github/workflows/cmake.yml` 原文
  （`runs-on: ubuntu-latest` → cmake → make → `./console_solver -i resources/text/commandline_sample_input.txt`）
  证据：`texassolver_research/console__.github__workflows__cmake.yml`
  链接：<https://github.com/bupticybee/TexasSolver/blob/console/.github/workflows/cmake.yml>

## 3. 命令行接口（src/console.cpp 原文）

```cpp
parser.addArgument("-i", "--input_file", 1, true);
parser.addArgument("-r", "--resource_dir", 1, true);   // 默认 ./resources
parser.addArgument("-m", "--mode", 1, true);           // holdem|shortdeck，默认 holdem
```

三种用法：

```bash
./console_solver -i input.txt        # 从文件读命令脚本（日志首行 "EXEC FROM FILE"）
cat input.txt | ./console_solver     # stdin（官方 Colab 用法）
./console_solver -m shortdeck -i x   # 短牌模式
```

## 4. 输入格式（逐行命令文本，非 JSON）

官方样例 `resources/text/commandline_sample_input.txt` 原文（证据文件同名保存）：

```
set_pot 50
set_effective_stack 200
set_board Qs,Jh,2h
set_range_ip AA,KK,QQ,JJ,TT,99:0.75,...,43s:0.5
set_range_oop QQ:0.5,JJ:0.75,...,43s
set_bet_sizes oop,flop,bet,50
set_bet_sizes oop,flop,raise,60
set_bet_sizes oop,flop,allin
... (turn/river 同结构)
set_allin_threshold 0.67
build_tree
set_thread_num 8
set_accuracy 0.5
set_max_iteration 200
set_print_interval 10
set_use_isomorphism 1
start_solve
set_dump_rounds 2
dump_result output_result.json
```

**关键语义**（`src/tools/CommandLineTool.cpp` processCommand() 源码挖出）：

| 命令 | 语义 |
|---|---|
| `set_pot N` | 双方各 commit N/2 |
| `set_effective_stack N` | 剩余有效筹码；内部 stack = N + pot/2 |
| `set_board` | **只接受 3/4/5 张牌**（=flop/turn/river 开局），否则 `throw`。**preflop 空 board 不可用** |
| `set_range_ip/oop` | `AA,AKs,AKo:0.75` 逗号分隔，`:x` 权重；也支持精确 combo `AhKh` |
| `set_bet_sizes ip\|oop,flop\|turn\|river,bet\|raise\|donk,N...` | **N 是底池百分比**（50=半池）；`allin` 是开关 |
| `set_accuracy x` | 总 exploitability ≤ x% pot 即收敛 |
| `set_dump_rounds N` | 导出街深：1=只当前街，2=+一条chance街（体积 x36~48） |
| 未知命令 | **只打印 `command not recognized` 不报错**——拼错会静默跳过，必须检查 stdout |

## 5. 输出格式（真实样本验证）

实物：`outputs_strategy_sample.json`（27.7MB，repo 自带 `resources/outputs/outputs_strategy.json`，
已下载到工作区）+ release zip 内样本。结构：

```json
{
  "node_type": "action_node",
  "player": 1,
  "actions": ["CHECK", "BET 4.0", "BET 98.0"],
  "strategy": {
    "actions": ["CHECK", "BET 4.0", "BET 98.0"],
    "strategy": {
      "ThTc": [0.9974, 0.00259, 8.39e-11],
      "AsAh": [1.0, 1.86e-08, 3.43e-12]
    }
  },
  "childrens": {
    "BET 98.0": {"node_type": "action_node", "player": 0, ...},
    "CALL": {"node_type": "chance_node", "deal_number": 36, "deal_cards": {"Ah": {}}}
  }
}
```

- combo 是精确两张牌 `ThTc`（rank 大写 + 花色小写），概率数组顺序与 `actions` 对齐
- 动作字符串如 `BET 98.0` 单位是绝对筹码
- **版本差异**：v0.2.0 release 二进制 chance 节点 key 是 `deal_cards`；当前 console 分支源码是
  `dealcards`（`PCfrSolver::reConvertJson`）。解析器两个 key 都兼容（solve_batch.py 已处理）
- `set_dump_rounds` 控制深度，每深一层体积膨胀 36-48 倍：flop-only ~27MB，dump_rounds=3 会 GB 级

## 6. 运行性能与耗时证据

README benchmark 表原文（spr=10 flop，双方range如样例）：

| solver | 线程 | 内存 | 精度 | 收敛时间 |
|---|---|---|---|---|
| piosolver 1.0 | 6 | 492MB | 0.29% | 242s |
| TexasSolver 0.1.0 | 6 | 1600MB | 0.275% | **172s** |

链接：<https://github.com/bupticybee/TexasSolver/tree/console#speed-benchmark-with-piosolver>
日志实物：`texassolver_research/console__benchmark__benchmark_outputs__texassolver_log.txt`

**对 GitHub 免费 runner（2 vCPU）的诚实外推**：

- 172s 是 6 线程、桌面 CPU；2 vCPU 且 CFR 并行效率非线性，估计 **6~15 分钟/单 flop spot（accuracy 0.5-1%）**
- 收敛目标放宽到 1% 可明显缩短（迭代数近似线性于 log(1/accuracy)，DiscountedCFR 收敛快）
- 内存 ~1.6GB@样例规模，7GB runner 有余量；但**范围宽度是内存主因**，过宽 range 可能爆内存
- 未验证项：2 vCPU 实测耗时（管线第一次跑就能得到实测值，manifest 里有 elapsed_sec）
- GPU 版（TexasSolverGPU 20x 加速）是另一个闭源/不同许可项目，GitHub runner 无 GPU，不用考虑

## 7. 现成二进制（免编译备选）

GitHub Releases API 实查：

| tag | Linux 资产 | 大小 | 下载量 |
|---|---|---|---|
| v0.2.0 | TexasSolver-v0.2.0-Linux.zip | 16.8MB | 7544 |
| v0.1.1 | TexasSolver-V0.1.1-Linux.zip | 16.9MB | — |
| v0.1.0 | TexasSolver-v0.1-Linux.zip | 16.8MB | — |

实物已下载验证：`texassolver_release_probe2/linux.zip` + `extracted/TexasSolver-v0.2.0-Linux/console_solver`
（x86-64 ELF，依赖只有 libstdc++/libm/libgomp/libgcc_s/libpthread/libc，无 Qt，ubuntu-latest 即跑）

**但 v0.2.0（2021-11）之后 console 分支有正确性修复**（exact-combo 自动关 isomorphism、
filterColliding 防 board 冲突等），推荐 CI 编译最新 console 分支——本管线默认走编译，
二进制缓存一次后增量复用。

## 8. Preflop 不可解的硬证据

`CommandLineTool.cpp` 原文：

```cpp
if(board_str_arr.size() == 3){ this->current_round = 1; }
else if(board_str_arr.size() == 4){ this->current_round = 2; }
else if(board_str_arr.size() == 5){ this->current_round = 3; }
else{ throw runtime_error(...); }
```

没有 0/1/2 张牌的分支 → **TexasSolver 结构上就是 postflop solver**。
因此管线的 preflop 部分是静态参考表（明确标注 NOT solver output），不假装解了 preflop。

## 9. 参考链接汇总

- 仓库: <https://github.com/bupticybee/TexasSolver>
- console 分支 README: <https://github.com/bupticybee/TexasSolver/tree/console>
- 官方 CI workflow: <https://github.com/bupticybee/TexasSolver/blob/console/.github/workflows/cmake.yml>
- 官方 Colab 玩具 demo: <https://colab.research.google.com/github/bupticybee/TexasSolver/blob/console/TexasSolverTechDemo.ipynb>
- 官方编译 Colab: <https://colab.research.google.com/drive/1NWDb53ypcKpkb3g3orzEBDeHAEkAIC7y>
- Java 版输出格式文档（C++ 输出相同）: <https://github.com/bupticybee/TexasHoldemSolverJava#reading-the-solvers-output>
- Releases: <https://github.com/bupticybee/TexasSolver/releases>
- GPU 版（提及，不用）: <https://bupticybee.github.io/texassolver_gpu_page>

## 10. 本管线搭建时的实测验证记录（2026-12-10，HarmonyOS aarch64 设备）

不是"假装跑通"——以下是在设备上真实执行过的验证，及明确的未验证项：

已验证：
- 4 个 python 工具全部语法编译通过；workflow YAML 经 PyYAML 解析结构正确（jobs/steps/matrix 完整）
- `gen_spots.py` 实际产出 16 个 flop archetype spot，board 格式/范围 token 全量校验通过（0 个非法 token）
- `solve_batch.py --dry-run` 生成的输入脚本逐命令对比官方样例：命令词汇是官方集合的真子集
- **解析器对真实 solver 输出验证**：用仓库自带 27.7MB `outputs_strategy.json`（v0.2.0 真实求解结果）
  跑 `_extract_nodes`：1810 个 action node 提取成功，combo 概率数组长度与 actions 对齐、概率和=1.0，
  chance 深度分层正确（flop 层 10 节点 / turn 层 1800 节点），解析耗时 77s（aarch64 设备；CI x86 更快）
- **端到端驱动逻辑**：用 mock solver（模拟官方 stdout 日志格式 + output_result.json 结构）跑通
  solve_one 全链路：输入脚本生成 → 子进程调用 → 日志 exploitability 提取（0.83 正确捕获）→
  gzip 产物写出 → manifest 落盘；错误路径（无 START SOLVING 日志）正确判 error
- **断点续跑**：指纹一致跳过、指纹变化重算，均实测符合预期
- `gen_preflop_tables.py` 产出 169 唯一手牌类，open/defend 表结构抽查合理（AA 3bet 0.65，72o 纯 fold）

未验证（留给 CI 首跑，README 有验证方法）：
- x86-64 solver 二进制真实求解耗时（本设备 aarch64 + noexec virtfs 无法运行 x86 ELF）
- cmake 编译 console 分支的实际耗时（设备上无完整 x86 工具链意义不大）
- dump_rounds=2 在 CI 上的产物体积实测

设备环境限制记录（与本管线无关但影响本地验证）：
- 工作区 virtfs 挂载 noexec 且 rename/unlink 被拒——本地验证用解释器 shim 绕过，
  CI Linux ext4 无此问题；solve_batch.py 的 save_manifest 已做 rename 失败回退兼容
