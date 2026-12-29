#!/usr/bin/env python3
"""把 data/fresh 的抓取结果打成离线包：
  data/fresh/details_all.jsonl.gz  （catalog 内每条的详情；缺失图片引用自动置空）
  data/fresh/appsearch.jsonl.gz    （查询词 → 下厨房 App 搜索前 20 名的 id 顺序）
  data/fresh/cards.jsonl.gz        （候选卡片统计，留档）
"""
from __future__ import annotations

import gzip
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRESH = os.path.join(ROOT, "data", "fresh")
OLD_DETAILS = os.path.join(ROOT, "data", "full", "details.jsonl")
NEW_DETAILS = os.path.join(FRESH, "details_new.jsonl")


def load_jsonl(path):
    out = {}
    if not os.path.exists(path):
        return out
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
                out[str(r["id"])] = r
            except Exception:
                continue
    return out


def referenced_xcf_ids():
    """线上库家宴菜单里已经引用的 xcf_id 必须进目录（包括用户新加的菜）。"""
    import sqlite3
    db = os.path.join(ROOT, "jiayan.db")
    if not os.path.exists(db):
        return []
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = c.execute(
            "SELECT DISTINCT r.xcf_id FROM event_dishes d JOIN recipes r ON r.id=d.recipe_id"
            " WHERE r.source='xcf' AND r.xcf_id IS NOT NULL").fetchall()
        c.close()
        return [r[0] for r in rows]
    except Exception:
        return []


def main():
    catalog = [l.strip() for l in open(os.path.join(FRESH, "catalog.txt"),
                                      encoding="utf-8") if l.strip()]
    # 热度榜 10 万的 id 也算目录（有详情的进 details_all，无详情的走 rank_cards 卡片）
    rank_path = os.path.join(FRESH, "rank_cards.jsonl.gz")
    if os.path.exists(rank_path):
        catalog += [str(json.loads(l)["id"]) for l in gzip.open(rank_path, "rt", encoding="utf-8")
                    if l.strip()]
        catalog = list(dict.fromkeys(catalog))
    old = load_jsonl(OLD_DETAILS)
    new = load_jsonl(NEW_DETAILS)
    extra = []
    for cid in referenced_xcf_ids():
        if cid not in catalog and (cid in old or cid in new):
            extra.append(cid)
    if extra:
        catalog = catalog + extra
        with open(os.path.join(FRESH, "catalog.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(catalog) + "\n")
        print(f"[bundle] appended referenced ids to catalog: {extra}")
    recs = []
    miss = []
    cleared = 0
    for cid in catalog:
        r = old.get(cid) or new.get(cid)
        if not r:
            miss.append(cid)
            continue
        r = dict(r)
        if r.get("cover") and not os.path.exists(os.path.join(ROOT, "static", r["cover"].lstrip("/"))):
            r["cover"] = ""
            cleared += 1
        if r.get("author_avatar") and not os.path.exists(
                os.path.join(ROOT, "static", r["author_avatar"].lstrip("/"))):
            r["author_avatar"] = ""
            cleared += 1
        si = r.get("step_images") or []
        for i, p in enumerate(si):
            if p and not os.path.exists(os.path.join(ROOT, "static", p.lstrip("/"))):
                si[i] = ""
                cleared += 1
        r["step_images"] = si
        recs.append(r)
    with gzip.open(os.path.join(FRESH, "details_all.jsonl.gz"), "wt", encoding="utf-8") as g:
        for r in recs:
            g.write(json.dumps(r, ensure_ascii=False) + "\n")
    # appsearch
    nq = 0
    usable = {r["id"] for r in recs}
    with open(os.path.join(FRESH, "appsearch.jsonl"), encoding="utf-8") as f, \
            gzip.open(os.path.join(FRESH, "appsearch.jsonl.gz"), "wt", encoding="utf-8") as g:
        for line in f:
            try:
                m = json.loads(line)
            except Exception:
                continue
            ids = [str(i) for i in m.get("ids") or [] if str(i) in usable]
            if m.get("q") and ids:
                g.write(json.dumps({"q": m["q"], "ids": ids}, ensure_ascii=False) + "\n")
                nq += 1
    # cards
    if os.path.exists(os.path.join(FRESH, "cards.jsonl")):
        with open(os.path.join(FRESH, "cards.jsonl"), encoding="utf-8") as f, \
                gzip.open(os.path.join(FRESH, "cards.jsonl.gz"), "wt", encoding="utf-8") as g:
            g.write(f.read())
    covers = sum(1 for r in recs if r.get("cover"))
    steps = sum(sum(1 for x in r.get("step_images", []) if x) for r in recs)
    print(f"[bundle] catalog={len(catalog)} details={len(recs)} missing_detail={len(miss)} "
          f"cleared_img_refs={cleared} covers={covers} step_imgs={steps} queries={nq}")
    if miss:
        print("  missing detail ids:", miss[:10])


if __name__ == "__main__":
    main()
