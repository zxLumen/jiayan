#!/usr/bin/env python3
"""用 server.normalize_detail_ingredients 全量重算离线详情包的用料明细与文本行（幂等）。

覆盖所有下厨房用量脏写法：
  名称尾数字+纯单位（生抽1/勺）→ 生抽/1勺；纯单位（盐/克）→ 适量；
  序号前缀（1.花椒）；名称自带数量（60克左右的鸡蛋/1只）→ 鸡蛋/1只；
  口语/符号用量（一小块、小半勺、1个半、各1个、十几粒、根据口味、👇、可选）→ 统一可解析写法或适量。
"""
from __future__ import annotations

import gzip
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server as J  # noqa: E402

FRESH = os.path.join(ROOT, "data", "fresh")
DETAILS = os.path.join(FRESH, "details_all.jsonl.gz")


def main():
    recs = []
    changed_recs = 0
    changed_items = 0
    with gzip.open(DETAILS, "rt", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            old_pairs = r.get("ingredients_detail") or []
            old_lines = r.get("ingredients") or []
            pairs = J.normalize_detail_ingredients(old_pairs)
            lines = J.detail_lines_from_ingredients(pairs)
            if pairs != old_pairs or lines != old_lines:
                changed_recs += 1
                changed_items += sum(1 for a, b in zip(old_pairs, pairs) if a != b) + abs(len(old_pairs) - len(pairs))
            r["ingredients_detail"] = pairs
            r["ingredients"] = lines
            recs.append(r)
    with gzip.open(DETAILS, "wt", encoding="utf-8") as g:
        for r in recs:
            g.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"[fix] records={len(recs)} changed_recs={changed_recs} changed_items~{changed_items}")


if __name__ == "__main__":
    main()
