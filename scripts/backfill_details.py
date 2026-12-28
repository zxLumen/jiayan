#!/usr/bin/env python3
"""热度榜 10 万补全：把卡片型菜谱（只有封面/用料名）按热度从高到低补详情 + 图片任务。

- 直接增量 UPDATE jiayan.db（运行中的服务详情页立即生效；搜索列表 SQL 也实时读 steps）
- 同时把新详情追加到 data/fresh/details_new.jsonl、图片任务追加到 data/fresh/img_jobs.jsonl
  （供 download_images.py --watch 实时下载，也供日后重建 bundle）
- 可断点续跑：只处理仍是 card_only 的行；全部完成后写 data/backfill/DONE
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import queue
import sqlite3
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "jiayan.db")
BACKFILL_DIR = os.path.join(ROOT, "data", "backfill")
FRESH = os.path.join(ROOT, "data", "fresh")
DETAILS_NEW = os.path.join(FRESH, "details_new.jsonl")
IMG_JOBS = os.path.join(FRESH, "img_jobs.jsonl")
DONE = os.path.join(BACKFILL_DIR, "DONE")

spec = importlib.util.spec_from_file_location(
    "harvest_all", os.path.join(ROOT, "scripts", "harvest_all.py"))
ha = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ha)
hx = ha.hx

# 复用 server._count_num（避免重复实现）
import sys  # noqa: E402
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import server as J  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()
    os.makedirs(BACKFILL_DIR, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    pending = [r["xcf_id"] for r in conn.execute(
        "SELECT xcf_id FROM recipes WHERE source='xcf' AND xcf_id IS NOT NULL"
        " AND detail_json LIKE '%\"_card_only\": true%' ORDER BY heat DESC, id ASC").fetchall()]
    total = len(pending)
    print(f"[backfill] pending card_only={total}", flush=True)
    if total == 0:
        with open(DONE, "w") as f:
            f.write(json.dumps({"ok": 0, "bad": 0, "ts": time.time()}))
        return
    q = queue.Queue()
    for x in pending:
        q.put(x)
    lock = threading.Lock()
    stats = {"ok": 0, "bad": 0, "err": 0}
    t0 = time.time()

    def update_db(rec, rid):
        blob = " ".join([rec.get("name", ""), rec.get("author") or "",
                         rec.get("desc") or "", " ".join(rec.get("ingredients") or []),
                         " ".join(rec.get("steps") or []),
                         " ".join(rec.get("labels") or [])]).lower()[:6000]
        heat = J._count_num((rec.get("stats") or {}).get("cooked"))
        conn.execute(
            "UPDATE recipes SET description=?, author=?, ingredients=?, steps=?,"
            " search_blob=?, image=?, detail_json=?, heat=? WHERE source='xcf' AND xcf_id=?",
            ((rec.get("desc") or "")[:2000], (rec.get("author") or "")[:40],
             json.dumps(rec.get("ingredients") or [], ensure_ascii=False),
             json.dumps(rec.get("steps") or [], ensure_ascii=False),
             blob, rec.get("cover") or "", json.dumps(rec, ensure_ascii=False), heat, rid))

    def worker():
        while True:
            rid = q.get()
            if rid is None:
                q.task_done()
                return
            try:
                d = hx.api_detail(rid)
                if isinstance(d, dict) and d.get("status") == "ok":
                    rec, jobs = ha.parse_detail(d["content"]["recipe"], rid)
                    with lock:
                        with open(DETAILS_NEW, "a", encoding="utf-8") as f:
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        if jobs:
                            with open(IMG_JOBS, "a", encoding="utf-8") as f:
                                for url, dest in jobs:
                                    f.write(json.dumps({"url": url, "dest": dest}) + "\n")
                        update_db(rec, rid)
                        stats["ok"] += 1
                        if stats["ok"] % 200 == 0:
                            dt = time.time() - t0
                            print(f"[backfill] ok={stats['ok']}/{total} bad={stats['bad']} "
                                  f"err={stats['err']} rate={stats['ok']/max(dt,1):.1f}/s "
                                  f"remaining={q.qsize()} ({dt:.0f}s)", flush=True)
                else:
                    with lock:
                        stats["bad"] += 1
                        with open(os.path.join(BACKFILL_DIR, "bad.txt"), "a") as f:
                            f.write(str(rid) + "\n")
            except Exception as e:  # noqa: BLE001
                with lock:
                    stats["err"] += 1
                    with open(os.path.join(BACKFILL_DIR, "err.txt"), "a") as f:
                        f.write(f"{rid}\t{str(e)[:100]}\n")
            finally:
                q.task_done()

    ths = [threading.Thread(target=worker, daemon=True) for _ in range(args.workers)]
    for t in ths:
        t.start()
    q.join()
    for _ in ths:
        q.put(None)
    for t in ths:
        t.join()
    with open(DONE, "w") as f:
        f.write(json.dumps({"total": total, **stats, "ts": time.time()}))
    print(f"[backfill] DONE total={total} ok={stats['ok']} bad={stats['bad']} "
          f"err={stats['err']} elapsed={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
