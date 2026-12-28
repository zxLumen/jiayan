#!/usr/bin/env python3
"""独立进程图片下载器：跟随 data/full/img_jobs.jsonl，把缺失的图片下载到 static/img/。

用法：
  python3 scripts/download_images.py --workers 96 --watch   # 跟随模式：等 data/full/DONE 且队列排空后退出
  python3 scripts/download_images.py --workers 96            # 一次性：把清单里缺的图全部补齐
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import http.client
import json
import os
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG_DIR = os.path.join(ROOT, "static", "img")
JOBS = os.path.join(ROOT, "data", "full", "img_jobs.jsonl")
DONE = os.path.join(ROOT, "data", "full", "DETAILS_DONE")

_tls = threading.local()


def _conn():
    c = getattr(_tls, "conn", None)
    if c is None:
        c = _tls.conn = http.client.HTTPSConnection("i2.chuimg.com", timeout=10)
    return c


def _valid(data: bytes) -> bool:
    # 头像缩略图可以小到 ~250B；以 RIFF/WEBP 或 JPEG 头判断有效性
    if len(data) < 60:
        return False
    return data[:4] == b"RIFF" or data[:2] == b"\xff\xd8"


def fetch(url: str, dest_abs: str) -> bool:
    if os.path.exists(dest_abs) and os.path.getsize(dest_abs) > 60:
        return True
    os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
    path = url.split("i2.chuimg.com", 1)[1]
    for _ in range(3):
        try:
            c = _conn()
            c.request("GET", path, headers={"User-Agent": "Mozilla/5.0",
                                            "Connection": "keep-alive"})
            r = c.getresponse()
            data = r.read()
            if r.status == 200 and _valid(data):
                tmp = dest_abs + ".part"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, dest_abs)
                return True
            if r.status in (400, 403, 404):
                return False
        except Exception:
            try:
                _tls.conn.close()
            except Exception:
                pass
            _tls.conn = None
    return False


def main():
    global JOBS, DONE
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=96)
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--jobs", default=JOBS)
    ap.add_argument("--done", default=DONE)
    args = ap.parse_args()
    JOBS, DONE = args.jobs, args.done
    print(f"[img] start workers={args.workers} watch={args.watch} jobs={JOBS}", flush=True)
    offset = 0
    known = set()
    pending = set()
    ok = skip = fail = 0
    lock = threading.Lock()
    t0 = time.time()
    ex = cf.ThreadPoolExecutor(args.workers)

    def done_cb(dest, fut):
        nonlocal ok, fail
        with lock:
            pending.discard(dest)
            if fut.result():
                ok += 1
            else:
                fail += 1
            n = ok + skip + fail
            if n % 2000 == 0:
                dt = time.time() - t0
                print(f"[img] ok={ok} skip={skip} fail={fail} rate={ok/max(dt,1):.1f}/s "
                      f"pending={len(pending)} ({dt:.0f}s)", flush=True)

    def submit(url, dest_rel):
        nonlocal skip
        if dest_rel in known:
            return
        known.add(dest_rel)
        dest_abs = os.path.join(IMG_DIR, dest_rel[len("/img/"):])
        if os.path.exists(dest_abs) and os.path.getsize(dest_abs) > 60:
            with lock:
                skip += 1
            return
        with lock:
            pending.add(dest_rel)
        fut = ex.submit(fetch, url, dest_abs)
        fut.add_done_callback(lambda f, d=dest_rel: done_cb(d, f))

    while True:
        if os.path.exists(JOBS):
            with open(JOBS, encoding="utf-8") as f:
                f.seek(offset)
                for line in f:
                    if not line.endswith("\n"):
                        break
                    offset += len(line.encode("utf-8"))
                    try:
                        j = json.loads(line)
                    except Exception:
                        continue
                    submit(j["url"], j["dest"])
        if args.watch and os.path.exists(DONE) and len(pending) == 0:
            # 再扫一遍尾巴确认没新任务
            time.sleep(1)
            size = os.path.getsize(JOBS) if os.path.exists(JOBS) else 0
            if size == offset and len(pending) == 0:
                break
        if not args.watch and len(pending) == 0:
            size = os.path.getsize(JOBS) if os.path.exists(JOBS) else 0
            if size == offset:
                break
        time.sleep(1.5)
    ex.shutdown(wait=True)
    print(f"[img] DONE ok={ok} skip={skip} fail={fail} elapsed={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
