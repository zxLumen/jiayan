#!/usr/bin/env python3
"""一次性抓取下厨房 App 搜索接口的「查询 → 前 20 名结果」快照（离线用，运行期绝不调线上）。

输入：data/fresh/queries.txt（每行一个搜索词）
输出：
  data/fresh/appsearch.jsonl  {"q": 查询词, "ids": [按 App 排名顺序的 20 个下厨房 id]}
  data/fresh/cards.jsonl      去重后的候选菜谱卡片（id/name/author/score/cooked/ingredients 等）
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import gzip
import importlib.util
import json
import os
import re
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRESH = os.path.join(ROOT, "data", "fresh")
QUERIES = os.path.join(FRESH, "queries.txt")
OUT = os.path.join(FRESH, "appsearch.jsonl")
CARDS = os.path.join(FRESH, "cards.jsonl")
DONE = os.path.join(FRESH, "SEARCH_DONE")
CORPUS = os.path.join(ROOT, "data", "xcf_recipes.jsonl.gz")

spec = importlib.util.spec_from_file_location(
    "harvest_xcf", os.path.join(ROOT, "scripts", "harvest_xcf.py"))
hx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hx)


def build_queries():
    from collections import Counter
    names, dishes, ings = Counter(), Counter(), Counter()
    corpus_names = []
    with gzip.open(CORPUS, "rt", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            nm = r["name"]
            corpus_names.append(nm)
            names[nm] += 1
            d = (r.get("dish") or "").strip()
            if d and d != "Unknown" and 2 <= len(d) <= 10:
                dishes[d] += 1
            for x in r.get("ings") or []:
                t = re.sub(r"^[\d.半一二两三四五六七八九十百]+[^\u4e00-\u9fff]*", "", str(x)).strip()
                if 2 <= len(t) <= 5 and re.match(r"^[\u4e00-\u9fff]+$", t):
                    ings[t] += 1
    qs = []
    seen = set()

    def add(q):
        q = (q or "").strip()
        if q and q not in seen:
            seen.add(q)
            qs.append(q)

    for q in hx.DEFAULT_QUERIES + hx.SAMPLE_NAMES:
        add(q)
    for nm, c in names.most_common():
        if c >= 2:
            add(nm)
    for d, c in dishes.most_common(1500):
        add(d)
    for w, c in ings.most_common(150):
        add(w)
    for w in ["家常菜", "下饭菜", "快手菜", "早餐", "午餐", "晚餐", "夜宵", "便当", "减脂餐",
              "宝宝辅食", "婴儿辅食", "烘焙", "蛋糕", "面包", "饼干", "甜品", "汤", "粥",
              "面条", "饺子", "包子", "馒头", "饼", "凉菜", "素菜", "荤菜", "海鲜", "牛肉",
              "猪肉", "鸡肉", "羊肉", "鱼", "虾", "豆腐", "鸡蛋", "土豆", "茄子", "番茄",
              "西兰花", "娃娃菜", "白菜", "蘑菇", "香菇", "木耳", "排骨", "五花肉", "鸡翅",
              "鸡腿", "牛腩", "可乐鸡翅", "红烧肉", "番茄炒蛋", "糖醋排骨", "麻婆豆腐",
              "鱼香肉丝", "宫保鸡丁", "酸辣土豆丝", "清蒸鲈鱼", "蒜蓉西兰花", "紫菜蛋花汤"]:
        add(w)
    return qs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--size", type=int, default=20)
    args = ap.parse_args()
    os.makedirs(FRESH, exist_ok=True)
    if not os.path.exists(QUERIES):
        qs = build_queries()
        with open(QUERIES, "w", encoding="utf-8") as f:
            f.write("\n".join(qs) + "\n")
    qs = [l.strip() for l in open(QUERIES, encoding="utf-8") if l.strip()]
    if args.limit:
        qs = qs[: args.limit]
    done = set()
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            for line in f:
                try:
                    done.add(json.loads(line)["q"])
                except Exception:
                    continue
    card_ids = set()
    if os.path.exists(CARDS):
        with open(CARDS, encoding="utf-8") as f:
            for line in f:
                try:
                    card_ids.add(str(json.loads(line)["id"]))
                except Exception:
                    continue
    todo = [q for q in qs if q not in done]
    print(f"[appsearch] queries={len(qs)} done={len(done)} todo={len(todo)} cards={len(card_ids)}",
          flush=True)
    lock = threading.Lock()
    new_cards = []
    t0 = time.time()
    n_done = 0
    n_err = 0
    n_ids = 0

    def work(q):
        nonlocal n_done, n_err, n_ids
        try:
            d = hx.api_search(q, size=args.size)
            items = []
            for x in (d.get("content") or {}).get("content") or []:
                o = (x.get("content") or {}).get("object") if isinstance(x, dict) else None
                if isinstance(o, dict) and o.get("id"):
                    items.append(o)
        except Exception as e:  # noqa: BLE001
            with lock:
                n_done += 1
                n_err += 1
            return {"q": q, "error": str(e)[:120]}
        ids = []
        cards = []
        for o in items:
            rid = str(o["id"])
            if rid not in ids:
                ids.append(rid)
            if rid not in card_ids:
                card_ids.add(rid)
                cards.append({
                    "id": rid, "name": o.get("name", ""),
                    "author": (o.get("author") or {}).get("name", ""),
                    "score": str(o.get("score") or ""),
                    "cooked": str((o.get("stats") or {}).get("n_cooked") or ""),
                    "dishes": str((o.get("stats") or {}).get("n_dishes") or ""),
                    "ings": [i.get("name", "") for i in (o.get("ingredient") or [])][:10],
                    "desc": (o.get("desc") or "")[:200],
                })
        with lock:
            n_done += 1
            n_ids += len(ids)
            with open(OUT, "a", encoding="utf-8") as f:
                f.write(json.dumps({"q": q, "ids": ids}, ensure_ascii=False) + "\n")
            if cards:
                with open(CARDS, "a", encoding="utf-8") as f:
                    for c in cards:
                        f.write(json.dumps(c, ensure_ascii=False) + "\n")
            if n_done % 100 == 0 or n_done == len(todo):
                dt = time.time() - t0
                print(f"[appsearch] {n_done}/{len(todo)} rate={n_done/max(dt,1):.1f}/s err={n_err} "
                      f"cards={len(card_ids)} ids={n_ids} ({dt:.0f}s)", flush=True)
        return {"q": q, "ids": ids}

    with cf.ThreadPoolExecutor(args.workers) as ex:
        list(ex.map(work, todo))
    with open(DONE, "w") as f:
        f.write(json.dumps({"queries": len(qs), "done": len(done) + len(todo), "err": n_err,
                            "cards": len(card_ids), "ts": time.time()}))
    print(f"[appsearch] DONE queries={len(todo)} err={n_err} cards={len(card_ids)} "
          f"elapsed={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
