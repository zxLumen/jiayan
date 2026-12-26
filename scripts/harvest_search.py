#!/usr/bin/env python3
"""全量图文采集·阶段1：按语料菜名逐个搜索下厨房，取最匹配的一条（exact/norm/top）。

输出 data/full/search.jsonl（每个菜名一行，断点续跑）；完成后写 data/full/SEARCH_DONE。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import gzip
import importlib.util
import json
import os
import threading
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FULL_DIR = os.path.join(ROOT, "data", "full")
CORPUS = os.path.join(ROOT, "data", "xcf_recipes.jsonl.gz")
SEARCH_OUT = os.path.join(FULL_DIR, "search.jsonl")
SEARCH_DONE = os.path.join(FULL_DIR, "SEARCH_DONE")

spec = importlib.util.spec_from_file_location(
    "harvest_xcf", os.path.join(ROOT, "scripts", "harvest_xcf.py"))
hx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hx)


def norm(s: str) -> str:
    import re
    return re.sub(r"[\s\W_]+", "", s or "").lower()


def load_names(limit=0):
    seen, names = set(), []
    with gzip.open(CORPUS, "rt", encoding="utf-8") as f:
        for line in f:
            nm = json.loads(line)["name"]
            if nm not in seen:
                seen.add(nm)
                names.append(nm)
    return names[:limit] if limit else names


def search_one(name: str, size: int):
    try:
        d = hx.api_search(name, size=size)
        items = []
        for x in d["content"].get("content", []):
            o = (x.get("content") or {}).get("object") or {}
            if o.get("id"):
                items.append(o)
    except Exception as e:  # noqa: BLE001
        return {"q": name, "id": None, "match": "err", "err": str(e)[:120]}
    exact = [o for o in items if o.get("name") == name]
    loose = [o for o in items if norm(o.get("name")) == norm(name)]
    cand = exact or loose or items
    if not cand:
        return {"q": name, "id": None, "match": "none"}

    def cooked(o):
        try:
            return float(str((o.get("stats") or {}).get("n_cooked") or 0).replace("万", "0000"))
        except Exception:
            return 0.0

    best = max(cand, key=cooked)
    match = "exact" if exact else ("loose" if loose else "top")
    return {"q": name, "id": str(best["id"]), "match": match,
            "api_name": best.get("name", ""),
            "cooked": str((best.get("stats") or {}).get("n_cooked") or ""),
            "score": str(best.get("score") or ""),
            "cands": [(str(o["id"]), o.get("name", "")) for o in (exact or loose or items)[:3]]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--size", type=int, default=10)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    os.makedirs(FULL_DIR, exist_ok=True)
    names = load_names(args.limit)
    done = set()
    if os.path.exists(SEARCH_OUT):
        with open(SEARCH_OUT, encoding="utf-8") as f:
            for line in f:
                try:
                    done.add(json.loads(line)["q"])
                except Exception:
                    continue
    todo = [n for n in names if n not in done]
    print(f"[search] names={len(names)} done={len(done)} todo={len(todo)}", flush=True)
    t0 = time.time()
    lock = threading.Lock()
    n_ok = n_err = 0
    n_done = 0

    def work(name):
        nonlocal n_done, n_ok, n_err
        rec = search_one(name, args.size)
        with lock:
            with open(SEARCH_OUT, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n_done += 1
            if rec.get("match") == "err":
                n_err += 1
            else:
                n_ok += 1
            if n_done % 200 == 0 or n_done == len(todo):
                dt = time.time() - t0
                print(f"[search] {n_done}/{len(todo)} rate={n_done/max(dt,1):.1f}/s "
                      f"err={n_err} eta={max(0,(len(todo)-n_done)/max(n_done/max(dt,1),0.1))/60:.1f}min "
                      f"({dt:.0f}s)", flush=True)

    with cf.ThreadPoolExecutor(args.workers) as ex:
        list(ex.map(work, todo))
    # 统计
    dist = Counter()
    with open(SEARCH_OUT, encoding="utf-8") as f:
        for line in f:
            try:
                dist[json.loads(line).get("match")] += 1
            except Exception:
                continue
    with open(SEARCH_DONE, "w") as f:
        f.write(json.dumps({"total": sum(dist.values()), "dist": dict(dist), "ts": time.time()}))
    print(f"[search] DONE total={sum(dist.values())} dist={dict(dist)} elapsed={time.time()-t0:.0f}s",
          flush=True)


if __name__ == "__main__":
    main()
