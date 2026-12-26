#!/usr/bin/env python3
"""从下厨房 App API 采集图文菜谱（封面图 + 步骤图 + 用料用量 + 小贴士 + 评分/做过/收藏…）。

两步：
  1) 搜索：按关键词列表调 /v2/search/universal_search_v2.json，收集候选菜谱（21 条/词）。
  2) 详情+图片：按热度取前 N 条调 /v2/recipes/show_v2.json，下载封面/步骤图/作者头像到
     static/img/xcf/<id>/，逐条追加 data/xcf_enriched.jsonl（断点续采）。

用法：python3 scripts/harvest_xcf.py --queries 220 --target 700
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import gzip
import hashlib
import json
import os
import random
import re
import string
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
IMG_DIR = os.path.join(ROOT, "static", "img", "xcf")
OUT_JSONL = os.path.join(DATA_DIR, "xcf_enriched.jsonl")
SEARCH_CACHE = os.path.join(DATA_DIR, "harvest_search.jsonl")
CORPUS = os.path.join(DATA_DIR, "xcf_recipes.jsonl.gz")

# ---- 下厨房 App API 签名参数（Android 7.1.5 / version 498 / 公开抓包整理） ----
SALT = (
    "1111794526631159597308202df30820248a00302010202044e2e2744300d06092a864886f70d01010505003081b2"
    "310b300906035504061302434e3110300e060355040813076265696a696e673110300e060355040713076265696a"
    "696e6731353033060355040a132c527569646920496e74657261637469766520546563686e6f6c6f6779284265"
    "696a696e672920436f2e4c746431353033060355040b132c527569646920496e74657261637469766520546563"
    "686e6f6c6f6779284265696a696e672920436f2e4c74643111300f0603550403130879696e206368656e302017"
    "0d3131303732363032333233365a180f33303130313132363032333233365a3081b2310b300906035504061302"
    "434e3110300e060355040813076265696a696e673110300e060355040713076265696a696e6731353033060355"
    "040a132c527569646920496e74657261637469766520546563686e6f6c6f6779284265696a696e672920436f2e"
    "4c746431353033060355040b132c527569646920496e74657261637469766520546563686e6f6c6f6779284265"
    "696a696e672920436f2e4c74643111300f0603550403130879696e206368656e30819f300d06092a864886f70d"
    "010101050003818d003081890281810091c096f447aced2889cab4dfbb1a8bb7854947f69f250907ca02f038c0"
    "d09e9a714008d50195d15a4165998a5ab81eaef67184736c3446ac8f5a6cd90bb1db7b99f264e50135ebbb2b45"
    "cf43a950b80a75d2ffde3fdd2318d22b6d7f5b43d99a54cb6ca256a03d1efad33493764e9bfd149e2a5d74a6ce"
    "e488a4c18c9a681f530203010001300d06092a864886f70d0101050500038181004399128f9f75cc133134456c3d"
    "afc17c7317a57c0f6d041508d98ec61f9194b3b9dc00dd804b6eb115940bad5ec5e436db4d2b8707bd24e74a41"
    "504c42829249fb7e2352d99d1d61de5ae999e21855c75bc721fb2987085e1c305784a9cab5f62ce3368ffe7cd4b"
    "a41b85201a6086920ab95596240488900997b8e735858141b"
)
API_KEY = "09844205d1de8adc26110817477a2b70"
VERSION = "498"
UA_APP = "Dalvik/2.1.0 (Linux; U; Android 6.0.1; Nexus 6P Build/MTC20L) xiachufang-android/7.1.5 Build/498"
HEADERS = {
    "geo-lat": "0.000000", "X-XCF-PSID": "16BAB521-9E9A-49D3-9049-9FF003496739",
    "connection_type": "2", "geo-accu": "0.000000", "carrier": "UNKNOWN",
    "geo-lon": "0.000000", "X-XCF-PDID": "00000000-13df-1f1c-9005-71fb0033c587",
    "User-Agent": UA_APP,
}

DEFAULT_QUERIES = """
红烧肉 糖醋排骨 可乐鸡翅 番茄炒蛋 西红柿炒鸡蛋 麻婆豆腐 宫保鸡丁 鱼香肉丝 酸辣土豆丝 蒜蓉西兰花
清蒸鲈鱼 紫菜蛋花汤 地三鲜 水煮肉片 回锅肉 青椒肉丝 干煸豆角 拔丝地瓜 锅包肉 木须肉
京酱肉丝 韭菜炒鸡蛋 冬瓜排骨汤 玉米排骨汤 小鸡炖蘑菇 啤酒鸭 黄焖鸡 三杯鸡 白切鸡 口水鸡
辣子鸡 卤肉饭 蛋炒饭 扬州炒饭 手抓饼 葱油拌面 炸酱面 阳春面 饺子 韭菜盒子
包子 馒头 花卷 葱油饼 煎饼果子 油条 皮蛋瘦肉粥 腊八粥 小米粥 银耳莲子羹
酸梅汤 蛋挞 戚风蛋糕 巴斯克芝士蛋糕 曲奇 雪花酥 牛轧糖 提拉米苏 凉皮 肉夹馍
酸菜鱼 烤鱼 水煮鱼 香辣虾 蒜蓉粉丝蒸扇贝 爆炒花甲 干锅花菜 酸汤肥牛 番茄牛腩 咖喱鸡
红烧排骨 红烧鱼 清蒸鱼 糖醋里脊 辣子鸡丁 蒜泥白肉 水煮牛肉 鱼香茄子 鱼香豆腐 家常豆腐
麻辣香锅 冒菜 麻辣烫 烤鸡翅 新奥尔良烤翅 盐焗鸡 猪肚鸡 冬瓜丸子汤 罗宋汤 番茄蛋汤
疙瘩汤 蒸蛋 蒸水蛋 鸡蛋羹 凉拌黄瓜 凉拌木耳 拍黄瓜 凉拌皮蛋 皮蛋豆腐 老醋花生
醋溜白菜 手撕包菜 干锅土豆片 狼牙土豆 土豆泥 土豆饼 南瓜饼 葱油拌面 三鲜馅饺子 韭菜猪肉饺子
红烧牛肉 番茄牛腩 酱牛肉 卤牛肉 红烧猪蹄 红烧鸡腿 照烧鸡腿 宫爆虾球 虾仁滑蛋 滑蛋虾仁
清炒虾仁 油焖大虾 蒜蓉虾 白灼虾 清蒸大闸蟹 螃蟹炒年糕 蚵仔煎 椒盐皮皮虾 干锅虾 香煎带鱼
红烧带鱼 豆豉蒸排骨 豉汁蒸排骨 粉蒸肉 梅菜扣肉 珍珠丸子 糯米丸子 糖醋鱼 松鼠桂鱼 剁椒鱼头
虎皮青椒 手撕杏鲍菇 蚝油生菜 蒜蓉油麦菜 清炒时蔬 上汤娃娃菜 白灼菜心 蒜蓉菠菜 香菇油菜 干煸四季豆
""".split()

SAMPLE_NAMES = ["红烧肉", "番茄炒蛋", "可乐鸡翅", "清蒸鲈鱼", "糖醋排骨", "麻婆豆腐",
                "宫保鸡丁", "酸辣土豆丝", "蒜蓉西兰花", "紫菜蛋花汤", "红烧排骨", "地三鲜"]


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def sign_params(data: dict) -> str:
    en = "".join(k + str(data[k]) for k in sorted(data))
    return md5(en + SALT)


def multipart(fields: dict, boundary: str) -> bytes:
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n')
    parts.append(f"--{boundary}--\r\n")
    return "".join(parts).encode()


def _opener():
    # api + image CDN 都走本机直连；不读环境代理
    return urllib.request.build_opener()


def api_search(keyword: str, size: int = 20, cursor: str = "", retries: int = 4):
    data = {
        "size": str(size), "_ts": str(int(time.time())), "origin": "android", "cursor": cursor,
        "q": keyword, "api_key": API_KEY, "via": "",
        "iem": "ef7ec25abb7cdf79da239378b7c8f987", "min_score": "", "order_by": "",
        "webp": "1", "recipe_mode": "simple", "operator": "and", "version": VERSION,
        "o1": "13AC71B3F30302808D2A4C8D9B2C40EFD47883DA", "min_n_dishes": "",
        "search_type": "1091", "prime": "", "os_version": "23",
        "nonce": "D6E652BC-7790-4E2D-A330-EC020CF1EA66",
    }
    data["api_sign"] = sign_params(data)
    boundary = "------" + "".join(random.sample(string.ascii_letters + string.digits, 32))
    body = multipart(data, boundary)
    headers = dict(HEADERS)
    headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(
                "https://api.xiachufang.com/v2/search/universal_search_v2.json",
                data=body, headers=headers)
            with _opener().open(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"search {keyword}: {last}")


def api_detail(rid: str, retries: int = 4):
    data = {"origin": "android", "version": VERSION, "api_key": API_KEY, "id": str(rid),
            "mode": "full", "_ts": str(int(time.time()))}
    data["api_sign"] = sign_params(data)
    qs = urllib.parse.urlencode(data)
    url = "https://api.xiachufang.com/v2/recipes/show_v2.json?" + qs
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=dict(HEADERS))
            with _opener().open(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"detail {rid}: {last}")


def _num(s) -> float:
    if s is None:
        return 0.0
    s = str(s).strip()
    m = re.match(r"^([\d.]+)\s*万", s)
    if m:
        return float(m.group(1)) * 10000
    m = re.match(r"^([\d.]+)", s)
    return float(m.group(1)) if m else 0.0


def build_queries(limit: int) -> list[str]:
    out = list(dict.fromkeys(SAMPLE_NAMES + DEFAULT_QUERIES))
    if limit <= len(out):
        return out[:limit]
    # 补语料里高频菜名 / dish
    names, dishes = Counter(), Counter()
    if os.path.exists(CORPUS):
        with gzip.open(CORPUS, "rt", encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                nm = (r.get("name") or "").strip()
                if 2 <= len(nm) <= 10:
                    names[nm] += 1
                if r.get("dish"):
                    dishes[r["dish"]] += 1
    for nm, _ in names.most_common(400):
        if nm not in out and re.search(r"[\u4e00-\u9fff]", nm):
            out.append(nm)
        if len(out) >= limit:
            return out[:limit]
    for nm, _ in dishes.most_common(400):
        if nm not in out and 2 <= len(nm) <= 10:
            out.append(nm)
        if len(out) >= limit:
            return out[:limit]
    return out[:limit]


def load_existing_ids():
    ids = set()
    if os.path.exists(OUT_JSONL):
        with open(OUT_JSONL, encoding="utf-8") as f:
            for line in f:
                try:
                    ids.add(str(json.loads(line)["id"]))
                except Exception:
                    continue
    return ids


def load_search_cache():
    cache = {}
    if os.path.exists(SEARCH_CACHE):
        with open(SEARCH_CACHE, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    cache[d["q"]] = d
                except Exception:
                    continue
    return cache


def fetch_image(url: str, dest: str, retries: int = 3) -> str:
    if os.path.exists(dest) and os.path.getsize(dest) > 300:
        return "cached"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with _opener().open(req, timeout=30) as r:
                b = r.read()
            if not b:
                raise RuntimeError("empty")
            tmp = dest + ".part"
            with open(tmp, "wb") as f:
                f.write(b)
            os.replace(tmp, dest)
            return f"{len(b)}B"
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.8 * (i + 1))
    raise RuntimeError(f"img {url}: {last}")


def img_url(ident: str, w: int, q: int = 72) -> str:
    return f"https://i2.chuimg.com/{ident}?imageView2/2/w/{w}/interlace/1/q/{q}/format/webp"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=int, default=220)
    ap.add_argument("--target", type=int, default=700)
    ap.add_argument("--detail-workers", type=int, default=4)
    ap.add_argument("--img-workers", type=int, default=16)
    ap.add_argument("--skip-images", action="store_true")
    args = ap.parse_args()
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(IMG_DIR, exist_ok=True)

    queries = build_queries(args.queries)
    print(f"[harvest] queries={len(queries)} target={args.target}", flush=True)

    # ---------- 1) 搜索 ----------
    cache = load_search_cache()
    todo = [q for q in queries if q not in cache]
    print(f"[harvest] search: cached={len(cache)} todo={len(todo)}", flush=True)
    lock = threading.Lock()

    def run_search(q):
        try:
            d = api_search(q)
            if d.get("status") != "ok":
                return {"q": q, "error": str(d)[:200]}
            items = []
            for it in d["content"].get("content", []):
                o = (it.get("content") or {}).get("object") or {}
                if not o.get("id"):
                    continue
                items.append({
                    "id": str(o["id"]), "name": o.get("name", ""),
                    "photo": o.get("photo280") or o.get("photo") or "",
                    "score": o.get("score", ""),
                    "n_cooked": (o.get("stats") or {}).get("n_cooked", "0"),
                    "n_dishes": (o.get("stats") or {}).get("n_dishes", "0"),
                    "author": (o.get("author") or {}).get("name", ""),
                    "ingredients": [x.get("name", "") for x in (o.get("ingredient") or [])][:8],
                })
            return {"q": q, "total": d["content"].get("total"), "items": items}
        except Exception as e:  # noqa: BLE001
            return {"q": q, "error": str(e)[:200]}

    t0 = time.time()
    done_q = 0
    with cf.ThreadPoolExecutor(2) as ex:
        for res in ex.map(run_search, todo):
            with lock:
                cache[res["q"]] = res
                with open(SEARCH_CACHE, "a", encoding="utf-8") as f:
                    f.write(json.dumps(res, ensure_ascii=False) + "\n")
                done_q += 1
                if done_q % 20 == 0 or done_q == len(todo):
                    print(f"[harvest] search {done_q}/{len(todo)} ({time.time()-t0:.0f}s)", flush=True)

    # ---------- 2) 候选排序 ----------
    cands = {}
    for q in queries:
        res = cache.get(q) or {}
        for it in res.get("items") or []:
            rid = it["id"]
            if rid not in cands:
                cands[rid] = dict(it, queries=[q])
            else:
                cands[rid]["queries"].append(q)
    existing = load_existing_ids()
    ranked = sorted(cands.values(), key=lambda c: (_num(c.get("n_cooked")), _num(c.get("score"))),
                    reverse=True)
    print(f"[harvest] candidates={len(cands)} existing={len(existing)}", flush=True)
    selected = [c for c in ranked if c["id"] not in existing][: args.target]
    print(f"[harvest] selected for detail={len(selected)}", flush=True)

    # ---------- 3a) 详情并发拉取 ----------
    t1 = time.time()

    def parse_detail(c):
        rid = c["id"]
        try:
            d = api_detail(rid)
            if d.get("status") != "ok":
                print(f"[harvest] detail fail {rid}: {str(d)[:120]}", flush=True)
                return None
            r = d["content"]["recipe"]
            author = r.get("author") or {}
            qty_re = re.compile(r"^(?:约|大约|大概)?\s*(?:\d|半|几|[一二两三四五六七八九十]|适量|少许|少量|若干)")
            ings, ings_detail = [], []
            for x in r.get("ingredient") or []:
                nm = (x.get("name") or "").strip()
                amt = (x.get("amount") or "").strip()
                if not nm:
                    continue
                ings_detail.append({"name": nm, "amount": amt})
                if amt and qty_re.match(amt):
                    ings.append((amt + nm).strip())
                else:
                    ings.append(nm)
            steps, step_imgs = [], []
            jobs = []
            cover_ident = (r.get("image") or {}).get("ident") or ""
            cover_path = f"/img/xcf/{rid}/cover.webp" if cover_ident else ""
            if cover_ident and not args.skip_images:
                jobs.append((img_url(cover_ident, 420, 72), os.path.join(IMG_DIR, rid, "cover.webp")))
            for st in r.get("instruction") or []:
                txt = (st.get("text") or "").strip()
                if not txt:
                    continue
                steps.append(txt)
                ident = st.get("ident") or ""
                n = len(steps)
                if ident and not args.skip_images:
                    p = f"/img/xcf/{rid}/step{n}.webp"
                    step_imgs.append(p)
                    jobs.append((img_url(ident, 300, 68), os.path.join(IMG_DIR, rid, f"step{n}.webp")))
                else:
                    step_imgs.append("")
            avatar_path = ""
            aident = ((author.get("image") or {}).get("ident") or "")
            if aident and not args.skip_images:
                avatar_path = f"/img/xcf/{rid}/author.webp"
                jobs.append((img_url(aident, 80, 75), os.path.join(IMG_DIR, rid, "author.webp")))
            stats = r.get("stats") or {}
            rec = {
                "id": str(rid),
                "name": r.get("name", ""),
                "desc": r.get("desc", "") or "",
                "author": author.get("name", ""),
                "author_avatar": avatar_path,
                "cover": cover_path,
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
                "queries": c.get("queries", [])[:5],
                "_jobs": jobs,
            }
            return rec
        except Exception as e:  # noqa: BLE001
            print(f"[harvest] detail error {rid}: {str(e)[:120]}", flush=True)
            return None

    parsed = []
    with cf.ThreadPoolExecutor(max(1, args.detail_workers)) as ex:
        for i, rec in enumerate(ex.map(parse_detail, selected)):
            if rec is not None:
                parsed.append(rec)
            if (i + 1) % 50 == 0 or i == len(selected) - 1:
                print(f"[harvest] detail {i+1}/{len(selected)} ok={len(parsed)} "
                      f"({time.time()-t1:.0f}s)", flush=True)

    # ---------- 3b) 图片并发下载 + 落盘 ----------
    t2 = time.time()
    all_jobs = [(u, p) for rec in parsed for (u, p) in rec.pop("_jobs")]
    img_ex = cf.ThreadPoolExecutor(args.img_workers)
    fails = [0]
    lock2 = threading.Lock()

    def _dl(u, p):
        try:
            return fetch_image(u, p)
        except Exception as e:  # noqa: BLE001
            with lock2:
                fails[0] += 1
            return "FAIL:" + str(e)[:80]

    futs = [img_ex.submit(_dl, u, p) for u, p in all_jobs]
    done_img = 0
    for f in cf.as_completed(futs):
        f.result()
        done_img += 1
        if done_img % 400 == 0:
            print(f"[harvest] img {done_img}/{len(all_jobs)} fails={fails[0]} "
                  f"({time.time()-t2:.0f}s)", flush=True)
    img_ex.shutdown(wait=True)

    out_f = open(OUT_JSONL, "a", encoding="utf-8")
    n_ok = 0
    for rec in parsed:
        rid = rec["id"]
        if rec["cover"] and not os.path.exists(os.path.join(IMG_DIR, rid, "cover.webp")):
            rec["cover"] = ""
        if rec["author_avatar"] and not os.path.exists(os.path.join(IMG_DIR, rid, "author.webp")):
            rec["author_avatar"] = ""
        rec["step_images"] = [
            p if (p and os.path.exists(os.path.join(IMG_DIR, rid, os.path.basename(p)))) else ""
            for p in rec["step_images"]]
        out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        n_ok += 1
    out_f.flush()
    out_f.close()
    print(f"[harvest] DONE ok={n_ok} imgs={len(all_jobs)} img_fail={fails[0]} "
          f"total_elapsed={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
