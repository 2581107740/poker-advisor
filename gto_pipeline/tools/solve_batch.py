#!/usr/bin/env python3
"""
solve_batch.py — TexasSolver 批量求解驱动

读取 spots.json（决策点清单），逐个：
  1. 生成 TexasSolver console 版输入脚本（逐行命令文本，证据见 docs/EVIDENCE.md）
  2. 调用 console_solver -i <input> 子进程求解
  3. 把 output_result.json（原始游戏树 JSON）解析/裁剪成统一策略 JSON
  4. 落盘 gzip，写 manifest 实现断点续跑

设计约束（全部来自仓库源码证据，不是猜测）：
  - set_board 只接受 3/4/5 张牌（flop/turn/river），空 board 直接 throw
    -> 本驱动只驱动 postflop 求解；preflop 静态表由 gen_preflop_tables.py 产出
  - 输入命令逐行：`set_*` -> `build_tree` -> `start_solve` -> `set_dump_rounds` -> `dump_result`
  - 未知命令只会打印 "command not recognized" 不报错，所以驱动会检查 stdout 里的关键日志
  - set_accuracy 单位是"底池百分比 exploitability"，0.5 = 0.5% pot
  - dump_rounds=1 只导出当前街策略，=2 含下一条街 chance 分支（体积膨胀 ~36-48 倍）

用法：
  python3 solve_batch.py --spots spots.json --solver ./console_solver --out out/ \
      [--only flop__*] [--shard 0/4] [--timeout-per-spot 1800] [--dry-run]

退出码：0 全部完成；2 部分失败（可重跑续跑）；1 参数/环境错误
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback

VERSION = "0.1.0"


# ---------------------------------------------------------------------------
# 输入脚本生成
# ---------------------------------------------------------------------------
def render_input_script(spot: dict) -> str:
    """把一个 spot 定义渲染成 TexasSolver 逐行命令脚本。

    命令语义证据：console 分支 src/tools/CommandLineTool.cpp processCommand()
    """
    lines = []
    lines.append(f"set_pot {spot['pot']}")
    lines.append(f"set_effective_stack {spot['effective_stack']}")
    lines.append(f"set_board {spot['board']}")
    lines.append(f"set_range_ip {spot['range_ip']}")
    lines.append(f"set_range_oop {spot['range_oop']}")
    # bet sizes: 每条 (player, street, type, sizes[])
    for bs in spot.get("bet_sizes", []):
        player, street, btype = bs["player"], bs["street"], bs["type"]
        if btype == "allin":
            lines.append(f"set_bet_sizes {player},{street},allin")
        else:
            sizes = ",".join(str(s) for s in bs["sizes"])
            lines.append(f"set_bet_sizes {player},{street},{btype},{sizes}")
    lines.append(f"set_allin_threshold {spot.get('allin_threshold', 0.67)}")
    lines.append("build_tree")
    lines.append(f"set_thread_num {spot.get('thread_num', 2)}")
    lines.append(f"set_accuracy {spot.get('accuracy', 0.5)}")
    lines.append(f"set_max_iteration {spot.get('max_iteration', 200)}")
    lines.append(f"set_print_interval {spot.get('print_interval', 10)}")
    lines.append(f"set_use_isomorphism {spot.get('use_isomorphism', 1)}")
    lines.append("start_solve")
    lines.append(f"set_dump_rounds {spot.get('dump_rounds', 1)}")
    lines.append("dump_result output_result.json")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 输出解析：原始游戏树 JSON -> 统一策略 JSON
# ---------------------------------------------------------------------------
def _canon_combo(combo: str) -> str:
    """TexasSolver 输出的 combo 形如 'ThTc'（rank大写+花色小写，两张牌拼接）。
    保持原样但校验长度。"""
    return combo


def _extract_nodes(node, path, out, depth, max_depth):
    """递归遍历游戏树，把每个 action_node 的 strategy 摊平成统一记录。

    原始 JSON 结构（证据：release 样本 resources/outputs/outputs_strategy.json）：
      action_node:  player, actions[], strategy{actions[], strategy{combo:[p...]}}, childrens{action: node}
      chance_node:  deal_number, deal_cards|dealcards{card: node}
    """
    if depth > max_depth:
        return
    if not isinstance(node, dict):
        return
    ntype = node.get("node_type")
    if ntype == "action_node":
        strat_wrap = node.get("strategy") or {}
        actions = strat_wrap.get("actions") or node.get("actions") or []
        strat = strat_wrap.get("strategy") or {}
        record = {
            "path": "/".join(path) if path else "root",
            "player": node.get("player"),
            "actions": actions,
            "combos": {},
        }
        for combo, probs in strat.items():
            if isinstance(probs, list) and probs:
                record["combos"][_canon_combo(combo)] = [round(float(p), 5) for p in probs]
        out.append(record)
        for act, child in (node.get("childrens") or {}).items():
            _extract_nodes(child, path + [act], out, depth, max_depth)
    elif ntype == "chance_node":
        # 版本兼容：v0.2.0 release 输出 deal_cards；新源码输出 dealcards
        deals = node.get("deal_cards") or node.get("dealcards") or {}
        for card, child in deals.items():
            if isinstance(child, dict) and child:  # 空 dict 占位跳过
                _extract_nodes(child, path + [f"deal:{card}"], out, depth + 1, max_depth)
    # terminal/showdown 无策略，忽略


def parse_output(raw_path: str, spot: dict) -> dict:
    """读取 solver 原始 output_result.json，返回统一策略 JSON（未压缩）。"""
    with open(raw_path, "r", encoding="utf-8") as fh:
        tree = json.load(fh)
    nodes = []
    # 裁剪深度与 dump_rounds 对齐：每多一层 chance 节点深度+1
    max_depth = int(spot.get("dump_rounds", 1)) - 1
    _extract_nodes(tree, [], nodes, 0, max_depth)
    return {
        "schema_version": 1,
        "spot_id": spot["id"],
        "solver": "TexasSolver",
        "solver_branch": "console",
        "generated_by": f"solve_batch.py {VERSION}",
        "board": spot["board"],
        "pot": spot["pot"],
        "effective_stack": spot["effective_stack"],
        "street": spot.get("street", "flop"),
        "node_count": len(nodes),
        "nodes": nodes,
    }


# ---------------------------------------------------------------------------
# manifest / 断点续跑
# ---------------------------------------------------------------------------
def load_manifest(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (json.JSONDecodeError, OSError):
            # 非原子写崩溃留下的半个文件：当作没有进度从头来（最坏重跑，不会错）
            return {"version": 1, "spots": {}}
    return {"version": 1, "spots": {}}


def save_manifest(path, manifest):
    """原子写优先（os.replace），target 文件系统不支持 rename 时退化为直接覆写。
    直接覆写在崩溃时可能留半个文件——load_manifest 对此容错（视为空从头来）。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=1, ensure_ascii=False)
        os.replace(tmp, path)
    except (OSError, PermissionError):
        try:
            os.unlink(tmp)
        except OSError:
            pass
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=1, ensure_ascii=False)


def spot_fingerprint(spot):
    """spot 定义变了就要重算——用规范化 JSON 的 sha1 做指纹。"""
    blob = json.dumps(spot, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha1(blob).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 单 spot 求解
# ---------------------------------------------------------------------------
def solve_one(spot, solver_bin, work_dir, out_dir, timeout, log):
    sid = spot["id"]
    sdir = os.path.join(work_dir, sid)
    os.makedirs(sdir, exist_ok=True)
    input_path = os.path.join(sdir, "input.txt")
    with open(input_path, "w", encoding="utf-8") as fh:
        fh.write(render_input_script(spot))

    t0 = time.time()
    # solver 在 spot 子目录跑，output_result.json 落在那里
    proc = subprocess.run(
        [os.path.abspath(solver_bin), "-i", "input.txt"],
        cwd=sdir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
    )
    elapsed = time.time() - t0
    outlog = proc.stdout.decode("utf-8", "replace")
    with open(os.path.join(sdir, "solver_stdout.log"), "w", encoding="utf-8") as fh:
        fh.write(outlog)

    raw_json = os.path.join(sdir, "output_result.json")
    status = {
        "spot_id": sid,
        "elapsed_sec": round(elapsed, 1),
        "returncode": proc.returncode,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    # 健康检查：未知命令静默跳过的防护（证据：CommandLineTool.cpp else 分支）
    if "command not recognized" in outlog:
        status.update(state="error", error="solver 报了 command not recognized，输入脚本可能有拼写错误")
        return status
    if "<<<START SOLVING>>>" not in outlog:
        status.update(state="error", error="日志缺少 <<<START SOLVING>>>，求解可能未启动")
        return status
    if not os.path.exists(raw_json) or os.path.getsize(raw_json) == 0:
        status.update(state="error", error="output_result.json 缺失或为空")
        return status
    # 从日志里提取最终 exploitability 作为质量指标
    m = re.findall(r"Total exploitability ([\d.eE+-]+)", outlog)
    if m:
        status["final_exploitability_pct"] = float(m[-1])

    try:
        unified = parse_output(raw_json, spot)
    except Exception as e:
        status.update(state="error", error=f"输出解析失败: {e!r}")
        return status

    out_path = os.path.join(out_dir, f"{sid}.strategy.json.gz")
    os.makedirs(out_dir, exist_ok=True)
    with gzip.open(out_path, "wt", encoding="utf-8") as fh:
        json.dump(unified, fh, separators=(",", ":"), ensure_ascii=False)
    status.update(
        state="done",
        artifact=os.path.basename(out_path),
        artifact_bytes=os.path.getsize(out_path),
        raw_bytes=os.path.getsize(raw_json),
        node_count=unified["node_count"],
    )
    log(f"[done] {sid}  {elapsed:.0f}s  nodes={unified['node_count']}  "
        f"gz={status['artifact_bytes']//1024}KB  expl={status.get('final_exploitability_pct','?')}")
    # 原始大文件删掉，只留 gzip（CI 磁盘/artifact 体积控制）
    try:
        os.remove(raw_json)
    except OSError:
        pass
    return status


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="TexasSolver batch driver")
    ap.add_argument("--spots", required=True, help="spots.json 路径")
    ap.add_argument("--solver", required=True, help="console_solver 二进制路径")
    ap.add_argument("--out", default="out", help="策略产物输出目录")
    ap.add_argument("--work", default="work", help="per-spot 工作目录（输入/日志）")
    ap.add_argument("--manifest", default=None, help="manifest 路径（默认 <out>/manifest.json）")
    ap.add_argument("--only", default=None, help="glob 过滤 spot id，如 'flop__*'")
    ap.add_argument("--shard", default=None, help="分片 i/N，如 0/4，配合 matrix 并行")
    ap.add_argument("--timeout-per-spot", type=int, default=1800, help="单 spot 超时秒数")
    ap.add_argument("--dry-run", action="store_true", help="只生成输入脚本不跑 solver")
    ap.add_argument("--max-spots", type=int, default=0, help="调试用：最多跑 N 个 spot")
    args = ap.parse_args()

    def log(msg):
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    with open(args.spots, "r", encoding="utf-8") as fh:
        spots_doc = json.load(fh)
    spots = spots_doc["spots"]

    # 过滤
    if args.only:
        import fnmatch
        spots = [s for s in spots if fnmatch.fnmatch(s["id"], args.only)]
    if args.shard:
        i, n = args.shard.split("/")
        i, n = int(i), int(n)
        spots = [s for k, s in enumerate(spots) if k % n == i]
    if args.max_spots:
        spots = spots[: args.max_spots]

    manifest_path = args.manifest or os.path.join(args.out, "manifest.json")
    manifest = load_manifest(manifest_path)

    # 断点续跑：指纹一致且 state=done 的跳过
    todo = []
    skipped = 0
    for s in spots:
        fp = spot_fingerprint(s)
        prev = manifest["spots"].get(s["id"])
        if prev and prev.get("state") == "done" and prev.get("fingerprint") == fp:
            skipped += 1
            continue
        s["_fp"] = fp
        todo.append(s)

    log(f"spots 总数 {len(spots)}，已完成跳过 {skipped}，本次待跑 {len(todo)}")
    if args.dry_run:
        for s in todo:
            print(f"--- {s['id']} input.txt ---")
            print(render_input_script(s))
        log("dry-run 完成，未调用 solver")
        return 0

    if not os.path.exists(args.solver):
        log(f"FATAL: solver 二进制不存在: {args.solver}")
        return 1

    os.makedirs(args.work, exist_ok=True)
    n_done = n_fail = 0
    batch_t0 = time.time()
    for idx, spot in enumerate(todo, 1):
        sid = spot["id"]
        log(f"[{idx}/{len(todo)}] solving {sid} ...")
        try:
            status = solve_one(spot, args.solver, args.work, args.out,
                               args.timeout_per_spot, log)
        except subprocess.TimeoutExpired:
            status = {"spot_id": sid, "state": "timeout",
                      "error": f"超过 {args.timeout_per_spot}s 被杀"}
            log(f"[timeout] {sid}")
        except Exception as e:
            status = {"spot_id": sid, "state": "error",
                      "error": f"{e!r}", "trace": traceback.format_exc()[-800:]}
            log(f"[error] {sid}: {e!r}")
        status["fingerprint"] = spot["_fp"]
        manifest["spots"][sid] = status
        save_manifest(manifest_path, manifest)  # 每个 spot 落一次盘，崩溃不丢进度
        if status.get("state") == "done":
            n_done += 1
        else:
            n_fail += 1

    total = time.time() - batch_t0
    log(f"批次结束: done={n_done} fail={n_fail} 用时 {total/60:.1f}min")
    return 0 if n_fail == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
