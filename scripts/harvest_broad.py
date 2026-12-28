#!/usr/bin/env python3
"""一次性「撒网」采集候选卡片：用一批常用单字/食材词逐页搜下厨房 App 搜索接口（每个词最多 1000 条），
收集所有候选卡片（名称/作者/封面 ident/评分/做过人数/食材名），供本地按热度排序取头部。

输出：
  data/rank/queries_done.jsonl  {"q": 词, "ids": [...]} 已完成词（断点续跑）
  data/rank/cards.jsonl         去重候选卡片 {id,name,author,score,cooked,dishes,ings,desc,cover_ident,photo280}
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import importlib.util
import json
import os
import re
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RANK = os.path.join(ROOT, "data", "rank")
DONE = os.path.join(RANK, "queries_done.jsonl")
CARDS = os.path.join(RANK, "cards.jsonl")

spec = importlib.util.spec_from_file_location(
    "harvest_xcf", os.path.join(ROOT, "scripts", "harvest_xcf.py"))
hx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hx)

SINGLE = "的 菜 肉 鸡 鱼 蛋 汤 面 饭 粥 饼 包 饺 糕 酥 酱 辣 香 炒 炖 煮 蒸 炸 烤 拌 烧 卤 煎 焖 焗 锅 煲 甜 酸 咸 鲜 蒜 姜 葱 椒 糖 醋 油 豆 瓜 茄 菇 笋 牛 猪 羊 鸭 鹅 虾 蟹 贝 奶 酪 芝 麻 果 梨 桃 莓 橙 柠 蕉 枣 莲 米 麦 粉 团 圆 卷 排 条 丝 片 丁 块 丸 肠 火 腊 泡 醉 罐 腐 干 茶 酒 蜜 仁 羹 糊 冻 塔 派 挞 露 冰 淋 巧 克 抹 寿 司 翅 腿 胸 脊 骨 蹄 爪 肚 筋 肝 腰 舌 耳 皮".split()
WORDS = """家常菜 下饭菜 快手菜 早餐 午餐 晚餐 夜宵 便当 减脂餐 宝宝辅食 辅食 烘焙 蛋糕 面包
饼干 甜品 海鲜 素菜 凉菜 汤羹 主食 小吃 零食 饮品 火锅 烧烤 炖菜 炒菜 蒸菜 卤味 酱料 腌菜 泡菜
年夜饭 宴客菜 下酒菜 糖水 蛋挞 布丁 慕斯 提拉米苏 戚风 吐司 欧包 贝果 司康 曲奇 雪花酥 牛轧糖
麻薯 芋圆 烧仙草 冰粉 双皮奶 杨枝甘露 酸梅汤 奶茶 咖啡 豆浆 果蔬汁 三明治 汉堡 披萨 意面 寿司
刺身 串串 麻辣烫 冒菜 米线 螺蛳粉 烤鸭 烧鹅 卤肉饭 咖喱 寿喜锅 寿喜烧 关东煮 小龙虾 大闸蟹""".split()
# 去掉重复 & 已有 1 字/2 字词
QUERIES = list(dict.fromkeys(SINGLE + WORDS))


def page_search(q: str, offset: int):
    cur = base64.b64encode(str(offset).encode()).decode() if offset else ""
    d = hx.api_search(q, size=20, cursor=cur)
    c = d.get("content") or {}
    items = c.get("content") or []
    objs = []
    for x in items:
        if not isinstance(x, dict):
            continue
        o = (x.get("content") or {}).get("object") if isinstance(x.get("content"), dict) else None
        if isinstance(o, dict) and o.get("id"):
            objs.append(o)
    return objs, bool((c.get("cursor") or {}).get("has_next"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=14)
    ap.add_argument("--max-pages", type=int, default=50)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    args = ap.parse_args()
    os.makedirs(RANK, exist_ok=True)
    done_path = DONE if args.shards <= 1 else DONE.replace(".jsonl", f"_s{args.shard}.jsonl")
    cards_path = CARDS if args.shards <= 1 else CARDS.replace(".jsonl", f"_s{args.shard}.jsonl")
    qs_all = QUERIES[: args.limit] if args.limit else QUERIES
    qs = [q for i, q in enumerate(qs_all) if i % args.shards == args.shard]
    done = {}
    for dp in ({DONE, done_path} if args.shards > 1 else {DONE}):
        if os.path.exists(dp):
            with open(dp, encoding="utf-8") as f:
                for line in f:
                    try:
                        m = json.loads(line)
                        done[m["q"]] = set(m.get("ids") or [])
                    except Exception:
                        continue
    known = set()
    card_files = [CARDS, cards_path] if args.shards > 1 else [CARDS]
    for cp in card_files:
        if os.path.exists(cp):
            with open(cp, encoding="utf-8") as f:
                for line in f:
                    try:
                        known.add(str(json.loads(line)["id"]))
                    except Exception:
                        continue
    todo = [q for q in qs if q not in done]
    print(f"[broad] queries={len(qs)} done={len(done)} todo={len(todo)} cards={len(known)}",
          flush=True)
    lock = threading.Lock()
    pages_total = [0]
    t0 = time.time()

    def run_query(q):
        ids, cards_new, pages = [], [], 0
        for pi in range(args.max_pages):
            off = pi * 20
            try:
                objs, has_next = page_search(q, off)
            except Exception as e:  # noqa: BLE001
                print(f"[broad] query {q!r} page {pi} err: {str(e)[:80]}", flush=True)
                break
            if not objs:
                break
            pages += 1
            for o in objs:
                rid = str(o["id"])
                if rid in ids:
                    continue
                ids.append(rid)
                with lock:
                    if rid not in known:
                        known.add(rid)
                        img = o.get("image") or {}
                        cards_new.append({
                            "id": rid, "name": o.get("name", ""),
                            "author": (o.get("author") or {}).get("name", ""),
                            "score": str(o.get("score") or ""),
                            "cooked": str((o.get("stats") or {}).get("n_cooked") or ""),
                            "dishes": str((o.get("stats") or {}).get("n_dishes") or ""),
                            "ings": [i.get("name", "") for i in (o.get("ingredient") or [])][:12],
                            "desc": (o.get("desc") or "")[:200],
                            "cover_ident": img.get("ident") or "",
                            "photo280": o.get("photo280") or o.get("photo") or "",
                        })
            if not has_next or len(ids) >= 1000:
                break
        with lock:
            pages_total[0] += pages
            with open(done_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"q": q, "pages": pages, "ids": ids}, ensure_ascii=False) + "\n")
            if cards_new:
                with open(cards_path, "a", encoding="utf-8") as f:
                    for c in cards_new:
                        f.write(json.dumps(c, ensure_ascii=False) + "\n")
            n_done = len(done) + 1
            done[q] = set(ids)
            if n_done % 5 == 0 or n_done == len(qs):
                dt = time.time() - t0
                print(f"[broad] {n_done}/{len(qs)} q={q!r} pages={pages_total[0]} "
                      f"cards={len(known)} rate={pages_total[0]/max(dt,1):.1f} pages/s "
                      f"({dt:.0f}s)", flush=True)

        return q

    with cf.ThreadPoolExecutor(args.workers) as ex:
        list(ex.map(run_query, todo))
    print(f"[broad] DONE queries={len(done)} pages={pages_total[0]} cards={len(known)} "
          f"elapsed={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
