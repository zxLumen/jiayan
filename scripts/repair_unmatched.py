#!/usr/bin/env python3
"""修补 search.jsonl 里没有可用详情的菜名：用裁剪变体重搜/补拉详情，并追加到 details.jsonl + img_jobs.jsonl。"""
from __future__ import annotations

import gzip
import importlib.util
import json
import os
import re
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FULL = os.path.join(ROOT, "data", "full")
SEARCH = os.path.join(FULL, "search.jsonl")
DETAILS = os.path.join(FULL, "details.jsonl")
IMG_JOBS = os.path.join(FULL, "img_jobs.jsonl")
CORPUS = os.path.join(ROOT, "data", "xcf_recipes.jsonl.gz")

spec = importlib.util.spec_from_file_location(
    "harvest_all", os.path.join(ROOT, "scripts", "harvest_all.py"))
ha = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ha)
hx = ha.hx


def variants(name: str):
    out = []
    def add(x):
        x = (x or "").strip(" -—－_：:|｜，,。.")
        if x and x not in out and x != name:
            out.append(x)
    add(re.sub(r"[（(].*?[)）]", "", name))
    add(re.split(r"[-—－|｜：:]", name)[0])
    parts = [p for p in re.split(r"[-—－|｜\s]+", name) if p]
    if len(parts) > 1:
        add(max(parts, key=len))
    add(re.sub(r"[（(].*?[)）]", "", re.split(r"[-—－|｜：:]", name)[0]))
    add(name[:6])
    add(re.sub(r"[a-zA-Z0-9]+$", "", name))
    return [v for v in out if len(v) >= 2]


def main():
    details = {}
    with open(DETAILS, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
                details[str(r["id"])] = r
            except Exception:
                continue
    corpus_names = []
    with gzip.open(CORPUS, "rt", encoding="utf-8") as f:
        for line in f:
            corpus_names.append(json.loads(line)["name"])
    uniq = list(dict.fromkeys(corpus_names))
    search = {}
    with open(SEARCH, encoding="utf-8") as f:
        for line in f:
            try:
                m = json.loads(line)
                search[m["q"]] = m
            except Exception:
                continue

    def ok_detail(name):
        m = search.get(name)
        if not m:
            return False
        if str(m.get("id")) in details:
            return True
        return any(str(c) in details for c, _ in (m.get("cands") or []))

    todo = [n for n in uniq if not ok_detail(n)]
    print(f"[repair] unmatched names: {len(todo)}", flush=True)
    fixed = 0
    new_detail_lines = []
    old = 0
    for name in todo:
        chosen = None
        for v in variants(name):
            try:
                d = hx.api_search(v, size=10)
            except Exception:
                time.sleep(1)
                continue
            items = []
            for x in d["content"].get("content", []):
                o = (x.get("content") or {}).get("object") or {}
                if o.get("id"):
                    items.append(o)
            if not items:
                continue
            # 优先选已有详情的；否则取第一个
            cand = next((o for o in items if str(o["id"]) in details), items[0])
            rid = str(cand["id"])
            if rid not in details:
                try:
                    dd = hx.api_detail(rid)
                    if dd.get("status") != "ok":
                        continue
                    rec, jobs = ha.parse_detail(dd["content"]["recipe"], rid)
                except Exception:
                    continue
                details[rid] = rec
                new_detail_lines.append(json.dumps(rec, ensure_ascii=False))
                with open(IMG_JOBS, "a", encoding="utf-8") as f:
                    for url, dest_rel in jobs:
                        f.write(json.dumps({"url": url, "dest": dest_rel}) + "\n")
            chosen = {"q": name, "id": rid, "match": "repaired",
                      "api_name": cand.get("name", ""), "cands": [[rid, cand.get("name", "")]]}
            print(f"[repair] {name} -> {rid} ({cand.get('name','')[:30]}) via '{v}'", flush=True)
            break
        if chosen:
            search[name] = chosen
            old += 1
            fixed += 1
        else:
            print(f"[repair] STILL UNMATCHED: {name}", flush=True)
    if new_detail_lines:
        with open(DETAILS, "a", encoding="utf-8") as f:
            for line in new_detail_lines:
                f.write(line + "\n")
    with open(SEARCH, "w", encoding="utf-8") as f:
        for q, m in search.items():
            f.write(json.dumps(m, ensure_ascii=False) + "\n")
    print(f"[repair] fixed={fixed}/{len(todo)} new_details={len(new_detail_lines)}", flush=True)


if __name__ == "__main__":
    main()
