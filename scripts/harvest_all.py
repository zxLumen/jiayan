#!/usr/bin/env python3
"""全量图文采集：把语料里全部 23,004 道菜谱按菜名匹配下厨房 App 公开接口，
把封面图 / 步骤图 / 作者头像 / 用料明细 / 小贴士 / 评分统计 / 原帖链接 全部搬到本地。

流水线（可断点续跑）：
  搜索(12 线程) → 详情(6 线程) → 图片(curl HTTP/2 多路复用，96 并发)
输出：
  data/full/search.jsonl   每个菜名的匹配结果 {q, id, match, ...}
  data/full/details.jsonl  每条下厨房菜谱的完整详情（含图片 ident）
  data/full/img_jobs.jsonl 图片任务清单 {url, dest}
  static/img/xcf/<id>/...  图片文件（cover.webp / stepN.webp / author.webp）
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import gzip
import importlib.util
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
FULL_DIR = os.path.join(DATA_DIR, "full")
IMG_DIR = os.path.join(ROOT, "static", "img")
CORPUS = os.path.join(DATA_DIR, "xcf_recipes.jsonl.gz")
SEARCH_OUT = os.path.join(FULL_DIR, "search.jsonl")
DETAILS_OUT = os.path.join(FULL_DIR, "details.jsonl")
IMG_JOBS = os.path.join(FULL_DIR, "img_jobs.jsonl")

spec = importlib.util.spec_from_file_location(
    "harvest_xcf", os.path.join(ROOT, "scripts", "harvest_xcf.py"))
hx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hx)

QTY_RE = re.compile(r"^(?:约|大约|大概)?\s*(?:\d|半|几|[一二两三四五六七八九十]|适量|少许|少量|若干)")


def norm(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", s or "").lower()


def img_urls(ident: str, w: int, q: int) -> str:
    return f"https://i2.chuimg.com/{ident}?imageView2/2/w/{w}/interlace/1/q/{q}/format/webp"


def parse_detail(r: dict, q: str) -> dict:
    rid = str(r["id"])
    author = r.get("author") or {}
    raw_pairs = []
    for x in r.get("ingredient") or []:
        nm = (x.get("name") or "").strip()
        amt = (x.get("amount") or "").strip()
        if nm:
            raw_pairs.append({"name": nm, "amount": amt})
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        import server as _sv  # 复用同一套用料清洗规则
        ings_detail = _sv.normalize_detail_ingredients(raw_pairs)
        ings = _sv.detail_lines_from_ingredients(ings_detail)
    except Exception:
        ings_detail = raw_pairs
        ings = [(x["amount"] + x["name"]).strip()
                if (x["amount"] and QTY_RE.match(x["amount"])) else x["name"]
                for x in raw_pairs]
    steps, step_idents, step_imgs, jobs = [], [], [], []
    cover_ident = (r.get("image") or {}).get("ident") or ""
    cover_path = f"/img/xcf/{rid}/cover.webp" if cover_ident else ""
    if cover_ident:
        jobs.append((img_urls(cover_ident, 320, 68), f"/img/xcf/{rid}/cover.webp"))
    for st in r.get("instruction") or []:
        txt = (st.get("text") or "").strip()
        if not txt:
            continue
        steps.append(txt)
        ident = st.get("ident") or ""
        step_idents.append(ident)
        if ident:
            p = f"/img/xcf/{rid}/step{len(steps)}.webp"
            step_imgs.append(p)
            jobs.append((img_urls(ident, 220, 58), p))
        else:
            step_imgs.append("")
    aident = ((author.get("image") or {}).get("ident") or "")
    avatar_path = f"/img/xcf/{rid}/author.webp" if aident else ""
    if aident:
        jobs.append((img_urls(aident, 60, 70), f"/img/xcf/{rid}/author.webp"))
    stats = r.get("stats") or {}
    return {
        "id": rid,
        "name": r.get("name", ""),
        "desc": r.get("desc", "") or "",
        "author": author.get("name", ""),
        "author_avatar": avatar_path,
        "cover": cover_path,
        "cover_ident": cover_ident,
        "avatar_ident": aident,
        "steps_idents": step_idents,
        "ingredients": ings,
        "ingredients_detail": ings_detail,
        "steps": steps,
        "step_images": step_imgs,
        "tips": (r.get("tips") or "").strip(),
        "score": str(r.get("score") or ""),
        "stats": {
            "cooked": stats.get("n_cooked", ""),
            "dishes": stats.get("n_dishes", ""),
            "collects": stats.get("n_collects", ""),
            "pv": stats.get("n_pv", ""),
            "comments": stats.get("n_comments", ""),
        },
        "difficulty": ((r.get("difficulty") or {}).get("text") or ""),
        "duration": ((r.get("duration") or {}).get("text") or ""),
        "published_at": (r.get("friendly_create_time") or ""),
        "categories": r.get("original_categories") or [],
        "labels": [x.get("text", "") for x in (r.get("labels") or []) if x.get("text")],
        "url": r.get("url") or f"https://www.xiachufang.com/recipe/{rid}/",
    }, jobs


def load_corpus_names():
    seen, names = set(), []
    with gzip.open(CORPUS, "rt", encoding="utf-8") as f:
        for line in f:
            nm = json.loads(line)["name"]
            if nm not in seen:
                seen.add(nm)
                names.append(nm)
    return names


class Pipeline:
    def __init__(self, args):
        self.args = args
        os.makedirs(FULL_DIR, exist_ok=True)
        self.search_done = {}
        self.detail_done = set()
        self.detail_queued = set()
        self.detail_q = queue.Queue()
        self.img_q = queue.Queue()
        self.img_seen = set()
        self.img_failed = []
        self.lock = threading.Lock()
        self.details_finished = threading.Event()
        self.t0 = time.time()
        self.n_search = 0
        self.n_detail = 0
        self.n_img_ok = 0
        self.n_img_skip = 0
        self._load_state()

    def _load_state(self):
        if os.path.exists(SEARCH_OUT):
            with open(SEARCH_OUT, encoding="utf-8") as f:
                for line in f:
                    try:
                        d = json.loads(line)
                        self.search_done[d["q"]] = d
                    except Exception:
                        continue
        n_s = len(self.search_done)
        if os.path.exists(DETAILS_OUT):
            with open(DETAILS_OUT, encoding="utf-8") as f:
                for line in f:
                    try:
                        self.detail_done.add(str(json.loads(line)["id"]))
                    except Exception:
                        continue
        n_d = len(self.detail_done)
        # 重建未完成的图片任务
        if os.path.exists(IMG_JOBS):
            with open(IMG_JOBS, encoding="utf-8") as f:
                for line in f:
                    try:
                        j = json.loads(line)
                        self._img_add(j["url"], j["dest"])
                    except Exception:
                        continue
        print(f"[all] resume: search={n_s} details={n_d} img_jobs={len(self.img_seen)} "
              f"({time.time()-self.t0:.0f}s)", flush=True)

    def _img_add(self, url, dest_rel):
        if dest_rel in self.img_seen:
            return
        self.img_seen.add(dest_rel)
        if os.path.exists(os.path.join(IMG_DIR, dest_rel[len('/img/'):])) and \
                os.path.getsize(os.path.join(IMG_DIR, dest_rel[len('/img/'):])) > 300:
            self.n_img_skip += 1
            return
        self.img_q.put((url, dest_rel))

    # ---------- 详情 ----------
    def detail_worker(self, wid: int):
        while True:
            rid = self.detail_q.get()
            if rid is None:
                self.detail_q.task_done()
                return
            try:
                d = hx.api_detail(rid)
                if d.get("status") == "ok":
                    rec, jobs = parse_detail(d["content"]["recipe"], rid)
                    with self.lock:
                        with open(DETAILS_OUT, "a", encoding="utf-8") as f:
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        for url, dest_rel in jobs:
                            with open(IMG_JOBS, "a", encoding="utf-8") as f:
                                f.write(json.dumps({"url": url, "dest": dest_rel}) + "\n")
                            self._img_add(url, dest_rel)
                        self.detail_done.add(str(rid))
                        self.n_detail += 1
                        if self.n_detail % 100 == 0:
                            print(f"[all] detail={self.n_detail} imgs_queued={len(self.img_seen)} "
                                  f"img_ok={self.n_img_ok} ({time.time()-self.t0:.0f}s)", flush=True)
                else:
                    print(f"[all] detail bad {rid}: {str(d)[:80]}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[all] detail err {rid}: {str(e)[:100]}", flush=True)
            finally:
                self.detail_q.task_done()

    # ---------- 图片（HTTP keep-alive 连接池） ----------
    def _img_thread(self):
        import http.client
        conn = None
        local_ok = 0
        while True:
            job = self.img_q.get()
            if job is None:
                self.img_q.task_done()
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
                return
            url, dest_rel = job
            dest_abs = os.path.join(IMG_DIR, dest_rel[len('/img/'):])
            try:
                if os.path.exists(dest_abs) and os.path.getsize(dest_abs) > 300:
                    with self.lock:
                        self.n_img_skip += 1
                    continue
                os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
                path = url.split('i2.chuimg.com', 1)[1]
                ok = False
                for attempt in range(3):
                    try:
                        if conn is None:
                            conn = http.client.HTTPSConnection("i2.chuimg.com", timeout=10)
                        conn.request("GET", path, headers={
                            "User-Agent": "Mozilla/5.0", "Connection": "keep-alive"})
                        resp = conn.getresponse()
                        data = resp.read()
                        if resp.status == 200 and len(data) > 300:
                            tmp = dest_abs + ".part"
                            with open(tmp, "wb") as f:
                                f.write(data)
                            os.replace(tmp, dest_abs)
                            ok = True
                            break
                        if resp.status in (404, 403):
                            break
                    except Exception:
                        try:
                            if conn:
                                conn.close()
                        except Exception:
                            pass
                        conn = None
                with self.lock:
                    if ok:
                        self.n_img_ok += 1
                        local_ok += 1
                        if self.n_img_ok % 2000 == 0:
                            dt = time.time() - self.t0
                            print(f"[all] img_ok={self.n_img_ok} skip={self.n_img_skip} "
                                  f"fail={len(self.img_failed)} rate={self.n_img_ok/max(dt,1):.1f}/s "
                                  f"({dt:.0f}s)", flush=True)
                    else:
                        self.img_failed.append((url, dest_abs))
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.img_failed.append((url, dest_abs))
                print(f"[all] img worker err: {str(e)[:80]}", flush=True)
            finally:
                self.img_q.task_done()

    def image_worker(self):
        if self.args.img_workers <= 0:
            # 图片由独立进程 scripts/download_images.py 消费 img_jobs.jsonl 下载（避免 GIL 抢占）
            return
        threads = [threading.Thread(target=self._img_thread, daemon=True)
                   for _ in range(self.args.img_workers)]
        for t in threads:
            t.start()
        # 等详情全部结束（不再有新图片任务）后，排空队列再收尾
        while not self.details_finished.is_set():
            time.sleep(0.5)
        self.img_q.join()
        for _ in threads:
            self.img_q.put(None)
        for t in threads:
            t.join()
        print(f"[all] images done ok={self.n_img_ok} skip={self.n_img_skip} "
              f"fail={len(self.img_failed)} ({time.time()-self.t0:.0f}s)", flush=True)

    # ---------- 搜索 ----------
    def search_one(self, name: str):
        try:
            d = hx.api_search(name, size=self.args.search_size)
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

    def run_search_all(self, names):
        todo = [n for n in names if n not in self.search_done]
        # 先按已有 search.jsonl 补投详情任务
        for rec in self.search_done.values():
            rid = rec.get("id")
            if rid and rid not in self.detail_done and rid not in self.detail_queued:
                self.detail_queued.add(rid)
                self.detail_q.put(rid)
        print(f"[all] unique names={len(names)} todo_search={len(todo)} "
              f"queued_detail={len(self.detail_queued)}", flush=True)
        write_lock = threading.Lock()
        done = 0

        def work(name):
            rec = self.search_one(name)
            nonlocal done
            with write_lock:
                with open(SEARCH_OUT, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                rid = rec.get("id")
                if rid and rid not in self.detail_done and rid not in self.detail_queued:
                    self.detail_queued.add(rid)
                    self.detail_q.put(rid)
                done += 1
                if done % 200 == 0 or done == len(todo):
                    print(f"[all] search {done}/{len(todo)} detail_q={self.detail_q.qsize()} "
                          f"details={self.n_detail} imgs={self.n_img_ok} "
                          f"({time.time()-self.t0:.0f}s)", flush=True)
            return rec

        with cf.ThreadPoolExecutor(self.args.search_workers) as ex:
            list(ex.map(work, todo))
        print(f"[all] search finished ({time.time()-self.t0:.0f}s); closing detail workers", flush=True)
        for _ in range(self.args.detail_workers):
            self.detail_q.put(None)

    def run(self):
        names = load_corpus_names()
        if self.args.limit:
            names = names[: self.args.limit]
        # 启动图片 worker 与详情 worker
        img_th = threading.Thread(target=self.image_worker, daemon=True)
        img_th.start()
        det_ths = [threading.Thread(target=self.detail_worker, args=(i,), daemon=True)
                   for i in range(self.args.detail_workers)]
        for t in det_ths:
            t.start()
        self.run_search_all(names)
        for t in det_ths:
            t.join()
        self.details_finished.set()
        img_th.join()
        # 汇总匹配分布
        dist = Counter(r.get("match") for r in self.search_done.values())
        with open(os.path.join(FULL_DIR, "DONE"), "w", encoding="utf-8") as f:
            f.write(str(time.time()))
        print(f"[all] DONE search={len(self.search_done)} details={len(self.detail_done)} "
              f"imgs_ok={self.n_img_ok} skip={self.n_img_skip} fails={len(self.img_failed)} "
              f"match_dist={dict(dist)} elapsed={time.time()-self.t0:.0f}s", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--search-workers", type=int, default=12)
    ap.add_argument("--detail-workers", type=int, default=6)
    ap.add_argument("--search-size", type=int, default=10)
    ap.add_argument("--curl-parallel", type=int, default=64)
    ap.add_argument("--img-batch", type=int, default=300)
    ap.add_argument("--img-timeout", type=int, default=8)
    ap.add_argument("--img-workers", type=int, default=96)
    args = ap.parse_args()
    Pipeline(args).run()


if __name__ == "__main__":
    main()
