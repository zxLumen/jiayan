#!/usr/bin/env python3
"""合并撒网候选卡片 → 按做过人数排前 100,000 → 写 rank 包 + 封面下载清单 + Top1万详情待补清单。"""
from __future__ import annotations

import glob
import gzip
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRESH = os.path.join(ROOT, "data", "fresh")
RANK = os.path.join(ROOT, "data", "rank")
OUT = os.path.join(FRESH, "rank_cards.jsonl.gz")
TOP_N = int(os.environ.get("RANK_TOP_N", "100000"))
DETAIL_TOP_N = int(os.environ.get("RANK_DETAIL_TOP_N", "10000"))


def num(v):
    s = str(v or "").strip()
    m = re.match(r"^([\d.]+)\s*万", s)
    if m:
        try:
            return float(m.group(1)) * 10000
        except Exception:
            return 0.0
    m = re.match(r"^([\d.]+)", s)
    try:
        return float(m.group(1)) if m else 0.0
    except Exception:
        return 0.0


def load_jsonl(path):
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
                if r.get("id"):
                    out[str(r["id"])] = r
            except Exception:
                continue
    return out


def main():
    old = load_jsonl(os.path.join(FRESH, "cards.jsonl"))
    broad = {}
    for path in sorted(glob.glob(os.path.join(RANK, "cards*.jsonl"))):
        for k, v in load_jsonl(path).items():
            base = broad.get(k, {})
            m = dict(base)
            m.update({kk: vv for kk, vv in v.items() if vv not in ("", None, [], {})})
            broad[k] = m
    cards = dict(old)
    for k, v in broad.items():
        base = cards.get(k, {})
        m = dict(base)
        m.update({kk: vv for kk, vv in v.items() if vv not in ("", None, [], {})})
        # 保留旧卡片里的字段（ing/desc/score/cooked 若新卡为空）
        for kk, vv in base.items():
            if not m.get(kk) and vv:
                m[kk] = vv
        cards[k] = m
    # 详情里已有的封面也算有图
    detail_ids = set()
    for path in (os.path.join(ROOT, "data", "full", "details.jsonl"),
                 os.path.join(FRESH, "details_new.jsonl")):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                        if r.get("id"):
                            detail_ids.add(str(r["id"]))
                    except Exception:
                        continue
    # 排序：做过人数降序 → 评分降序 → id
    items = sorted(cards.values(),
                   key=lambda c: (num(c.get("cooked")), num(c.get("score")), str(c.get("id"))),
                   reverse=True)
    top = items[:TOP_N]
    out_recs = []
    jobs = []
    for c in top:
        cid = str(c["id"])
        ings = c.get("ings") or []
        if isinstance(ings, str):
            ings = [x.strip() for x in ings.split(",") if x.strip()]
        rec = {
            "id": cid, "name": c.get("name", ""), "author": c.get("author", ""),
            "score": str(c.get("score") or ""), "cooked": str(c.get("cooked") or ""),
            "dishes": str(c.get("dishes") or ""), "ings": ings[:15],
            "desc": (c.get("desc") or "")[:200],
            "cover_ident": c.get("cover_ident") or "",
            "photo280": c.get("photo280") or "",
        }
        rec["has_cover"] = bool(rec["cover_ident"] or rec["photo280"] or cid in detail_ids)
        out_recs.append(rec)
        dest = f"/img/xcf/{cid}/cover.webp"
        if not os.path.exists(os.path.join(ROOT, "static", dest.lstrip("/"))):
            if rec["cover_ident"]:
                url = ("https://i2.chuimg.com/" + rec["cover_ident"] +
                       "?imageView2/2/w/320/interlace/1/q/68/format/webp")
                jobs.append({"url": url, "dest": dest})
            elif rec["photo280"]:
                jobs.append({"url": rec["photo280"], "dest": "/img/xcf/%s/cover.webp" % cid})
    with gzip.open(OUT + ".tmp", "wt", encoding="utf-8") as g:
        for r in out_recs:
            g.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(OUT + ".tmp", OUT)
    with open(os.path.join(RANK, "img_jobs.jsonl"), "w", encoding="utf-8") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
    # 前 1 万需补详情的 id（已有详情的跳过）
    need = [c["id"] for c in out_recs[:DETAIL_TOP_N] if c["id"] not in detail_ids]
    with open(os.path.join(RANK, "need_top10k.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(need) + "\n")
    # 把需补详情的 id 追加进 catalog.txt（build_fresh_bundle 只接受目录内 id）
    cat_path = os.path.join(FRESH, "catalog.txt")
    have = set(l.strip() for l in open(cat_path, encoding="utf-8") if l.strip())
    add = [x for x in need if x not in have]
    if add:
        with open(cat_path, "a", encoding="utf-8") as f:
            f.write("\n".join(add) + "\n")
    with open(os.path.join(RANK, "stats.json"), "w", encoding="utf-8") as f:
        json.dump({"pool": len(cards), "top": len(out_recs), "cover_jobs": len(jobs),
                   "need_details_top10k": len(need), "catalog_added": len(add)}, f)
    print(f"[rank] pool={len(cards)} top={len(out_recs)} cover_jobs={len(jobs)} "
          f"need_details_top10k={len(need)} catalog_added={len(add)}")
    print("  top5:", [(c["name"][:16], c["cooked"], c["score"]) for c in out_recs[:5]])


if __name__ == "__main__":
    main()
