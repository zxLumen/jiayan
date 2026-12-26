#!/usr/bin/env python3
"""全量图文采集·阶段2：跟随 data/full/search.jsonl 里的匹配 id，拉详情并登记图片任务。

输出：data/full/details.jsonl（每条下厨房菜谱一行，含图片 ident）、data/full/img_jobs.jsonl；
读完且队列排空后写 data/full/DETAILS_DONE（供 download_images.py 收尾）。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import queue
import threading
import time

import importlib.util

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FULL_DIR = os.path.join(ROOT, "data", "full")
SEARCH_OUT = os.path.join(FULL_DIR, "search.jsonl")
SEARCH_DONE = os.path.join(FULL_DIR, "SEARCH_DONE")
DETAILS_OUT = os.path.join(FULL_DIR, "details.jsonl")
IMG_JOBS = os.path.join(FULL_DIR, "img_jobs.jsonl")
DETAILS_DONE = os.path.join(FULL_DIR, "DETAILS_DONE")

spec = importlib.util.spec_from_file_location(
    "harvest_all", os.path.join(ROOT, "scripts", "harvest_all.py"))
ha = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ha)
hx = ha.hx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()
    os.makedirs(FULL_DIR, exist_ok=True)
    done = set()
    if os.path.exists(DETAILS_OUT):
        with open(DETAILS_OUT, encoding="utf-8") as f:
            for line in f:
                try:
                    done.add(str(json.loads(line)["id"]))
                except Exception:
                    continue
    t0 = time.time()
    q = queue.Queue()
    queued = set(done)
    lock = threading.Lock()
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
                        with open(DETAILS_OUT, "a", encoding="utf-8") as f:
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        with open(IMG_JOBS, "a", encoding="utf-8") as f:
                            for url, dest_rel in jobs:
                                f.write(json.dumps({"url": url, "dest": dest_rel}) + "\n")
                        stats["ok"] += 1
                        if stats["ok"] % 200 == 0:
                            dt = time.time() - t0
                            print(f"[details] ok={stats['ok']} bad={stats['bad']} err={stats['err']} "
                                  f"q={q.qsize()} rate={stats['ok']/max(dt,1):.1f}/s ({dt:.0f}s)",
                                  flush=True)
                else:
                    with lock:
                        stats["bad"] += 1
            except Exception as e:  # noqa: BLE001
                with lock:
                    stats["err"] += 1
                print(f"[details] err {rid}: {str(e)[:90]}", flush=True)
            finally:
                q.task_done()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(args.workers)]
    for t in threads:
        t.start()

    offset = 0
    while True:
        new = []
        if os.path.exists(SEARCH_OUT):
            with open(SEARCH_OUT, encoding="utf-8") as f:
                f.seek(offset)
                for line in f:
                    if not line.endswith("\n"):
                        break
                    offset += len(line.encode("utf-8"))
                    try:
                        rid = str(json.loads(line).get("id") or "")
                    except Exception:
                        continue
                    if rid and rid not in queued:
                        queued.add(rid)
                        new.append(rid)
        for rid in new:
            q.put(rid)
        done_search = os.path.exists(SEARCH_DONE)
        if done_search and q.qsize() == 0 and not new:
            # 再读一次尾巴确认
            time.sleep(0.5)
            sz = os.path.getsize(SEARCH_OUT) if os.path.exists(SEARCH_OUT) else 0
            if sz == offset:
                break
        time.sleep(1.0)
    q.join()
    for _ in threads:
        q.put(None)
    for t in threads:
        t.join()
    with open(DETAILS_DONE, "w") as f:
        f.write(json.dumps({"total": len(queued), "ok": stats, "ts": time.time()}))
    print(f"[details] DONE ok={stats['ok']} bad={stats['bad']} err={stats['err']} "
          f"elapsed={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
