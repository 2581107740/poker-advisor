#!/usr/bin/env python3
"""
build_index.py — 汇总所有 shard 产物，生成 index.json 供 APK 查询层使用。

index.json 内容：
  - 每个已完成 spot 的元数据（board/category/节点数/产物文件名/大小/exploitability）
  - preflop 表元数据
  - 数据质量标记（exploitability 越界会标 quality:"rough"）

APK 查询路径：翻前查 preflop_tables.json；翻后按 board 纹理匹配最近 archetype，
读对应 strategy.json.gz 中根节点（或指定 path）的 combos 策略。
"""
import argparse
import gzip
import json
import os
import glob


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", required=True)
    ap.add_argument("--shards", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    # 合并 manifest
    entries = {}
    for mpath in glob.glob(os.path.join(args.shards, "strategy-shard-*", "manifest.json")):
        with open(mpath, encoding="utf-8") as fh:
            man = json.load(fh)
        for sid, st in man.get("spots", {}).items():
            # 后到的 shard 不覆盖已有 done（理论上 id 不重叠）
            if sid not in entries or st.get("state") == "done":
                entries[sid] = st

    spots_index = []
    for sid, st in sorted(entries.items()):
        if st.get("state") != "done":
            spots_index.append({"spot_id": sid, "state": st.get("state", "unknown"),
                                "error": st.get("error")})
            continue
        # 读 gzip 头部拿元数据（board/category 在文件里）
        gz = os.path.join(args.dist, st.get("artifact", ""))
        meta = {"spot_id": sid, "state": "done"}
        if os.path.exists(gz):
            try:
                with gzip.open(gz, "rt", encoding="utf-8") as fh:
                    doc = json.load(fh)
                meta.update(
                    board=doc.get("board"),
                    street=doc.get("street"),
                    node_count=doc.get("node_count"),
                    file=st.get("artifact"),
                    file_bytes=st.get("artifact_bytes"),
                )
            except Exception as e:
                meta["index_error"] = repr(e)
        expl = st.get("final_exploitability_pct")
        if expl is not None:
            meta["exploitability_pct"] = expl
            meta["quality"] = "good" if expl <= 1.5 else ("rough" if expl <= 3.0 else "poor")
        spots_index.append(meta)

    out = {
        "schema_version": 1,
        "kind": "gto_dataset_index",
        "preflop": {
            "file": "preflop_tables.json",
            "kind": "preflop_static_reference",
            "note": "静态参考范围，非 solver 输出",
        },
        "postflop": spots_index,
        "stats": {
            "spots_done": sum(1 for s in spots_index if s.get("state") == "done"),
            "spots_total": len(spots_index),
        },
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    print(f"index written: {out['stats']}")


if __name__ == "__main__":
    main()
