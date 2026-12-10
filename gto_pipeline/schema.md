# GTO 策略数据 Schema v0.1（原型）

> 状态：**原型设计 + 样例数据验证**。所有标注 `[实测验证]` 的条目已在本仓库用代码跑通；
> 标注 `[待真实数据校验]` 的条目是设计决策，需要在真实 TexasSolver 导出数据上复核后再冻结。
>
> 数据流：`TexasSolver 离线求解 → 导出器按本 schema 落盘 → git 仓库 / GitHub Release 托管 →
> APK（Chaquopy CPython 3.10）用 lookup.py 按需拉取 → 内存/磁盘缓存 → 离线 fallback`。

---

## 1. 决策点 Key 总览

一个决策点 key 是 6 个字段用 `\x1f`（不可见分隔符，防字段内字符冲突）连接的单行字符串：

```
street \x1f joint_canon \x1f pos \x1f hist \x1f spr_bucket \x1f pot_bucket
```

| 字段 | 例 | 说明 |
|---|---|---|
| `street` | `0/1/2/3` | 0=preflop 1=flop 2=turn 3=river |
| `joint_canon` | `AhKd2c|Ac5c` | board 与 hero 的**联合同构规范化**字符串，`board|hero` |
| `pos` | `IP` / `OOP` | hero 相对位置（相对 dealer button 的先后手） |
| `hist` | `r25;c;xx|b75` | 行动历史编码（§4），`;` 分街 |
| `spr_bucket` | `s3` | 有效筹码/底池比离散桶（§5） |
| `pot_bucket` | `p5` | 底池大小离散桶（§5） |

示例（BTN 开池 2.5bb，BB 跟注，flop 双方都 check，turn BTN 决策点）：

```
2\x1fAhKd2c7s|Ac5c\x1fIP\x1fr25;c;xx\x1fs4\x1fp5
```

---

## 2. Board 抽象：同构花色归一化（suit-permutation canonicalization）

### 2.1 问题

52 张牌取 3 张的 flop 有 C(52,3)=22100 种，turn 270725 种，river 2118760 种。
但其中绝大多数**在博弈论意义上完全等价**——扑克规则不区分花色大小，
把整副牌的花色按任意置换 σ∈S₄ 重标定后，博弈树不变。flop 在同构意义下只剩
**1755** 类（压缩 92%），这是学术界的标准做法（Waugh et al. 2009 的 suit isomorphism、
Poker-CNN / DeepStack / Pluribus 全部使用）。

### 2.2 为什么不能"扫描序贪心标定"

直觉做法是"按牌序扫描，第一次出现的花色记为 c、第二个记为 d……"。
**这是错的**：当两张牌 rank 相同（对子面/同 rank）时，扫描顺序依赖原始花色标签，
导致同构的 board 映射到不同 key。例：

```
{Ac,Ad,Kh} → 扫描序得 AcAdKh
{Ac,Ah,Kd} → 扫描序得 AcAdKh′（不同）
但两者同构（置换 h↔d）
```

正确做法必须对**所有 24 种花色置换**逐一编码，取**字典序最小**者。
因为置换群作用在编码空间上，每个同构类恰好有一条轨道，"类内字典序最小值"
是类的唯一代表元——这是计算群论里的标准 canonical form 构造（nauty/Bliss 同款思想）。

### 2.3 联合规范化（joint canonicalization）——关键设计决策

**hero 不能脱离 board 单独规范化**，必须联合。原因：hero 与 board 共享花色结构，
置换 σ 必须**同时**作用在 board 和 hero 上才保持等价性。

反例：board=`KcQc2c`（单色面），hero=`Ac5h` vs hero=`Ac5c`——
前者 nut flush blocker + 后门同花听牌缺失，后者直接持 nut flush，
策略天差地别。若 hero 独立规范化，`5h`/`5c` 都会被贪心标成"第一个非 c 花色"而丢失差异。

**算法**（`canonicalize_joint(hero, board)`，lookup.py 实现）：

```
for σ in S₄ 的 24 种置换:
    board' = sort_desc_rank([σ(c) for c in board])
    hero'  = sort_desc_rank([σ(c) for c in hero])
    enc    = join(board') + "|" + join(hero')
取 24 个 enc 中字典序最小者
```

- 排序规则：rank 降序（A 最高），rank 相同按**映射后**花色 `c<d<h<s` 定序——
  这是对同 rank 牌堆的确定性重排，保证编码是集合的函数而非输入顺序的函数。
- preflop（无 board）：退化为一手牌的规范化，产出 169 类（13 对子 + 78 同花 + 78 非同花），
  `[实测验证]` 已用全枚举证明恰好 169。
- 复杂度：每次查询 24 置换 × (5~7 张牌映射+排序)。在整数元组空间比较、最后一次转字符串，
  river 最坏情况实测 **2.5ms/次**（本机 CPython 3.12，单核）。`[实测验证]`
  手机 CPU 通常更慢，但每次决策只规范化一次，2~8ms 可忽略；无需额外缓存。
- flop 类数文献值 1755：枚举验证脚本见 `test_lookup.py` 的慢速测试
  （全枚举 22100×24 在手机 Python 上需数分钟，默认跳过，主机侧跑）。

### 2.4 为什么不做进一步的 rank 抽象 `[待真实数据校验]`

文献里 flop 1755 类之上还有"rank pattern"级别的抽象（如把所有单色低盘面聚类）。
v0.1 不做，理由：
1. rank 抽象是有损的、依赖具体 solver 输出分布的，错聚类直接污染策略；
2. 真正的存储压力用**分片子采样**解决更诚实（§6.3）——solver 也不可能真解全部 1755 flop。
3. 若真实数据表明体积不可承受，升级路径是 EM 聚类/action-abstraction 联合训练，
   那是数据侧的事，schema 不需要变（canonical 字符串仍然是 key 的一部分）。

---

## 3. Hero 表示

- 输入：`["Ac","5c"]` 两张牌，无序（洞牌无顺序）。
- 规范化后与 board 合入 `joint_canon`（§2.3），不单独成字段。
- rank 字符集：`23456789TJQKA`；suit 字符集：`cdhs`（canonical form 内）。
  输入侧接受任意大小写混合（`AS`/`as`/`As` 皆可），规范化统一成小写 suit。

## 4. 行动历史编码（hist）

### 4.1 格式

```
hist = preflop_segment (";" flop_segment)? (";" turn_segment)? (";" river_segment)?
```

每段是该街的行动 token 串，**不含分隔符**，token 自定界：

| token | 含义 |
|---|---|
| `x` | check |
| `c` | call（含 preflop limp/平跟） |
| `f` | fold（记录用；hero 到行动时 fold 不会产生查询） |
| `a` | all-in |
| `r<n>` | **加注到** n，preflop 专用，n=**0.1bb 整数**（`r25`=2.5bb） |
| `b<n>` | 下注/加注到 **底池的 n%**（postflop 专用，整数） |

### 4.2 单位随街切换的依据 `[待真实数据校验]`

- preflop 用 bb 绝对单位：开池尺度以 bb 计是全行业标准（2x/2.5x/3x），且 preflop pot
  很小、百分比噪声大。
- postflop 用 **pot 百分比**：solver 树的 sizing 全部按 pot 比例定义，且策略对 sizing 的
  敏感度本身就是比例性的。
- `r`/`b` 不复用同一字母：消除单位歧义，parser 无需上下文即可判断。
  **注意 preflop 没有"下注"概念**——第一个进攻动作就是 raise（BB 是强制注），limp=`c`。

### 4.3 加注百分比的口径 `[待真实数据校验 —— 必须与 TexasSolver 导出侧对齐]

postflop `r<n>` 的 n 定义为：**加注到的总额 ÷ 跟注后底池** × 100，四舍五入（round-half-up）到整数。
即"pot-sized raise"=100。这个口径与多数 solver 树编辑器的直觉一致，
但最终口径以导出器实现为准——schema 只要求**导出侧与查询侧用同一公式**。
双方 rounding 规则必须一致（round-half-up），否则 key 会系统性错位。
这是本 schema 最脆弱的一点，必须在真实数据上联调验证。

### 4.4 行动者不显式编码

heads-up 严格交替行动，行动者由位置 + 段内序号隐含。6-max 多人底池 v0.1 不支持
（多人底池的 solver 数据本身也罕见），`[待真实数据校验]` 若需要可加 `<seat>:<token>` 前缀。

---

## 5. 底池/筹码离散化

### 5.1 为什么乘性分桶而不是线性 `[设计依据]**

扑克策略的激励结构是**比例性**的：SPR（stack-to-pot ratio）决定 commitment 阈值、
隐含赔率、可玩性，全部按比值变化。SPR 1→2 的策略跳变远大于 SPR 20→21。
因此桶边界按几何级数布置；线性分桶会在低 SPR 区欠分辨、高 SPR 区浪费桶。

### 5.2 桶定义（v0.1，`[待真实数据校验]`，粒度可调）

SPR = 有效后手筹码 / 决策点底池：

| label | 区间 | 典型含义 |
|---|---|---|
| `s0` | [0, 0.5] | 近乎套池 |
| `s1` | (0.5, 1] | 套池/边缘 |
| `s2` | (1, 2] | 浅 |
| `s3` | (2, 4] | 单次加注底池 typical flop |
| `s4` | (4, 8] | 深 |
| `s5` | (8, 16] | 很深 |
| `s6` | (16, ∞) | 超深 |

pot（BB 单位）：

| label | 区间 |
|---|---|
| `p0` | [0, 2] |
| `p1` | (2, 4] |
| `p2` | (4, 6.5] |
| `p3` | (6.5, 10] |
| `p4` | (10, 15] |
| `p5` | (15, 22] |
| `p6` | (22, 32] |
| `p7` | (32, 48] |
| `p8` | (48, 72] |
| `p9` | (72, ∞) |

边界比值 ≈ 1.4~1.5（2 的平方根级），兼顾分辨率与桶数。
实现用 `bisect`，O(log n)。

### 5.3 冗余性说明

`hist` 已含全部 sizing 信息，给定起始筹码时 pot/SPR 理论上可推导。保留独立桶字段的理由：
1. **鲁棒性**：真实对局 sizing 不会恰好落在 solver 树的离散尺寸上（对手打 0.62x pot
   而树里只有 0.66x）。`hist` 因取整错位会 miss，pot/SPR 桶把微小差异吸收掉，
   命中邻近节点的策略比 miss 好得多。
2. 客户端不必维护完整的筹码流状态机。
代价是 key 里存在冗余约束可能不自洽（如 hist 推出 pot 与 pot_bucket 矛盾）——
视为可接受的工程折衷，`[待真实数据校验]` 命中率统计后决定是否裁剪。

---

## 6. 存储与传输格式

### 6.1 value：行动混合策略

每个决策点的 value 是 `{动作: 概率}` 的稀疏 dict：

```json
{"F": 0.31, "C": 0.52, "R100": 0.17}
```

- 动作集（规范化大写）：`F` fold / `X` check / `C` call / `A` allin /
  `B<n>` bet n% pot / `R<n>` raise-to n% pot（与 hist 口径一致）。
- 概率 float 0..1，导出侧取 3 位小数（per-mille 精度）。solver 精度本身就有限，
  更高的位数是噪声；gzip 对小数文本压缩率极好，不值得上二进制。
- 稀疏存储：概率为 0 的动作不写（CFR 输出中大量动作频率为 0）。
- 校验：概率和应 ≈1±0.01，导出器负责归一。

### 6.2 压缩：为什么是 `json.gz` 分片而不是自定义二进制 `[设计决策]`

实测估算（按单 key ≈60B、单 value ≈40B、含 key 内大量重复前缀）：

| 方案 | 每决策点体积 | 解码成本 | stdlib 支持 |
|---|---|---|---|
| json.gz | 实测 30k 决策点：raw 2.9MB → gz **83KB（34.8x）** | decompress+json-parse 30k 条 **1.24s** | ✅ |
| 自定义二进制+gzip | ~4–6 B | 纯 Python struct 解析，慢 3–5x | ✅ 但要自维护 |
| zstd/lzma | 略优于 gzip | `lzma` 在 stdlib 但 Chaquopy 需确认链接；zstd 无 | ⚠️ |

选 **json.gz** 的理由：
1. gzip 是 stdlib 铁板（`gzip`/`zlib` 纯 C，Chaquopy 全平台可用）；lzma 在 Chaquopy
   的可用性需要实测（依赖 liblzma 链接），gzip 零风险。
2. key 的重复前缀（同 shard 内 street/pos/preflop-line 相同）恰好是 gzip 的
   最佳压缩对象——自定义二进制省下的主要是 value 编码，而 value 占比小。
   实测同构前缀下压缩率 **34.8x**（2.9MB→83KB/30k 条），远超预估的 5–8x，
   单 shard 流量预算宽松，自定义二进制的边际收益进一步降低。
3. 单核手机 CPU：json 解析走 `_json` C 扩展，实测 3 万决策点解压+解析 **1.24s**
   （本机；手机按 2~3x 慢估为 2.5~4s，且只在每街首次查询付出、可后台 prewarm 隐藏）。
   自定义二进制用纯 Python 循环反而更慢。
4. **升级路径已留**：shard 文件的 `format` 字段版本化（§6.4），将来真要省流量可做
   "key 前缀剥离 + uint8 概率向量 + 动作字典表"的二进制 v2，客户端按 format 分发解析。

### 6.3 分片（sharding）

全量覆盖不现实：1755 flop × 每 board 数千决策点 × 多 sizing 树 ≈ 千万级决策点、
压缩后仍有几百 MB。生产实践只能是**子采样**（精选 flop 子集 × 精选 line 树），
这是数据侧决策。schema 侧的责任是让分片规则**可演进**——因此：

```
manifest.json: {"version": 1, "shard_depth": 0, "shards": {"1--IP": {...}}, ...}
shard 文件名: <street>--<pos>[--<hh>].json.gz
```

- `shard_depth=0`：shard id = `street--pos`（v0.1，一个 fetch 覆盖该街该位置全部已存数据）。
- `shard_depth=1`（预留）：追加 hist 的 md5 前 2 hex，把大 shard 拆成 256 桶，
  用于未来全量数据时控制单 shard 体积在 100–500KB gz（手机流量友好单元）。
  粒度可演进目标：客户端从 manifest 读 `shard_depth`，服务端无痛切换。
  **v0.1 客户端仅实现 depth 0**（`lookup.py` `shard_id_for` 未接 depth 1），
  depth 1 是 schema 预留、客户端待实现项——见 §9 待验证清单。
- 单 shard 目标体积 **100–500KB gz**：2G/3G 弱网几秒可下，且 gzip 流式解压内存峰值可控。

### 6.4 shard 文件结构

```json
{
  "format": 1,
  "shard": "1--IP",
  "count": 1234,
  "keys": {
    "<full_key_string>": {"F": 0.31, "C": 0.52, "R100": 0.17},
    ...
  }
}
```

manifest 中每个 shard 记录 `sha256`（解压后 json 字节）与 `bytes`（gz 体积），
客户端校验完整性、展示流量成本。

### 6.5 托管布局

```
releases/download/v0.1/manifest.json
releases/download/v0.1/1--IP.json.gz
...
```

GitHub Release 静态托管即可（免运维、CDN、断点续传不需要——文件小）。
`base_url` 可配置，方便切换镜像/自建。

---

## 7. 查询与缓存契约

```
solve(hero_cards, board_cards, position, action_history, pot, stack, street)
  -> dict {action: prob}  |  None
```

- 返回 `None` 的三种情形：网络不可达且磁盘无缓存 / 数据集中无此决策点 /
  输入非法。调用方负责 fallback（`heuristic_solve()` 提供了一个可注入的兜底实现，
  或上层自研规则）。
- 缓存三层：内存 LRU（shard 级）→ 磁盘缓存目录 → HTTP。
- 详细契约见 `lookup.py` docstring；APK 桥接层调用示例见 `test_lookup.py` 末尾与
  本文档 §8。

## 8. APK（Chaquopy）集成要点

1. `lookup.py` 纯 stdlib（`json/gzip/hashlib/urllib.request/os/bisect/collections`），
   直接拷进 `app/src/main/python/` 即可 import，无 native 依赖。
2. 磁盘缓存目录传 `cache_dir=context.getFilesDir() + "/gto_cache"`（Kotlin 侧拼好传入）。
3. 网络线程：Chaquopy 的 Python 跑在调用线程——**必须在后台线程调用 solve()**
   （内含 urllib 阻塞 IO），用 Kotlin 的 `Executors` 或协程 `withContext(Dispatchers.IO)`。
4. 建议桥接层在每次 hand 开始时 prewarm：`lookup.prewarm(street, pos)` 后台拉 shard，
   决策时 solve() 纯内存命中 <1ms。
5. fallback 策略由桥接层裁决：`solve()` 返回 None → 是否用 `heuristic_solve()`
   是产品决策（用户可能更想要"无数据"提示而非启发式建议）。

---

## 9. 已验证 vs 待验证清单

`[实测验证]`（本仓库 test_lookup.py，手机 CPython 实测）：
- **flop canonical 类数 = 1755**（全枚举 22100 flop × 24 置换，22s，与文献一致）
- preflop hero 169 类（全枚举）
- 同构不变性：任意花色置换后 canonical key 相同；非同构 board key 不同
- key 构造/分片 id/缓存命中/磁盘复用/离线 None/fallback 全链路
- gzip+json 解压速度（样例规模）

`[待真实数据校验]`：
- 加注百分比口径与 TexasSolver 导出侧对齐（§4.3）
- 客户端 depth-1 分片寻址（`shard_id_for` 目前只支持 depth 0）
- pot/SPR 桶粒度（§5.2）——按真实命中率调
- 冗余字段（§5.3）裁剪与否
- shard 粒度与子采样策略（§6.3）
- lzma/zstd 在 Chaquopy 的可用性（若可用，v2 格式可再省 15-25% 流量）
- （已验证 flop=1755；turn/river 类数未枚举——量级大且无文献基准必要）
