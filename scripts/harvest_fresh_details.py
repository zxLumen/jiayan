#!/usr/bin/env python3
"""一次性补齐新目录里缺的下厨房详情（只跑一次；运行期家宴不调外网）。"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import importlib.util
import json
import os
import queue
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRESH = os.path.join(ROOT, "data", "fresh")
NEED = os.path.join(FRESH, "need_details.txt")
OUT = os.path.join(FRESH, "details_new.jsonl")
JOBS = os.path.join(FRESH, "img_jobs.jsonl")
DONE = os.path.join(FRESH, "DETAILS_DONE")

spec = importlib.util.spec_from_file_location(
    "harvest_all", os.path.join(ROOT, "scripts", "harvest_all.py"))
ha = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ha)
hx = ha.hx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()
    os.makedirs(FRESH, exist_ok=True)
    need = [l.strip() for l in open(NEED, encoding="utf-8") if l.strip()]
    done = set()
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            for line in f:
                try:
                    done.add(str(json.loads(line)["id"]))
                except Exception:
                    continue
    todo = [x for x in dict.fromkeys(need) if x not in done]
    print(f"[fresh-details] need={len(need)} done={len(done)} todo={len(todo)}", flush=True)
    q = queue.Queue()
    for x in todo:
        q.put(x)
    lock = threading.Lock()
    t0 = time.time()
    stats = {"ok": 0, "bad": 0, "err": 0}

    def worker():
        while True:
            rid = q.get()
            if rid is None:
                q.task_done()
                return
            try:
                d = hx.api_detail(rid)
                if d.get("status") == "ok":
                    rec, jobs = ha.parse_detail(d["content"]["recipe"], rid)
                    with lock:
                        with open(OUT, "a", encoding="utf-8") as f:
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        with open(JOBS, "a", encoding="utf-8") as f:
                            for url, dest in jobs:
                                f.write(json.dumps({"url": url, "dest": dest}) + "\n")
                        stats["ok"] += 1
                        if stats["ok"] % 200 == 0:
                            dt = time.time() - t0
                            print(f"[fresh-details] ok={stats['ok']} bad={stats['bad']} "
                                  f"err={stats['err']} rate={stats['ok']/max(dt,1):.1f}/s ({dt:.0f}s)",
                                  flush=True)
                else:
                    with lock:
                        stats["bad"] += 1
            except Exception as e:  # noqa: BLE001
                with lock:
                    stats["err"] += 1
                print(f"[fresh-details] err {rid}: {str(e)[:80]}", flush=True)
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
        f.write(json.dumps({"ok": stats, "ts": time.time()}))
    print(f"[fresh-details] DONE ok={stats['ok']} bad={stats['bad']} err={stats['err']} "
          f"elapsed={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
