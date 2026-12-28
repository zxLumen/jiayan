#!/usr/bin/env python3
"""修复下厨房详情里「名字末尾带数字 + 用量只有单位」的脏数据：
  ('茄子2','根') -> ('茄子','2根')   ('生抽1','勺') -> ('生抽','1勺')   ('酱油0.5','勺') -> ('酱油','0.5勺')
并据此重建每条的 ingredients 文本行（供采购汇总解析）。
"""
from __future__ import annotations

import gzip
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRESH = os.path.join(ROOT, "data", "fresh")
DETAILS = os.path.join(FRESH, "details_all.jsonl.gz")

BARE_UNITS = {
    "kg", "KG", "g", "G", "mg", "MG", "l", "L", "ml", "ML", "千克", "公斤", "克", "斤", "两",
    "磅", "毫克", "升", "毫升", "分升", "个", "只", "根", "片", "瓣", "块", "条", "颗", "粒",
    "把", "棵", "头", "枚", "张", "朵", "段", "节", "盒", "袋", "瓶", "罐", "听", "包", "杯",
    "碗", "勺", "汤匙", "茶匙", "匙", "滴", "团", "份", "支", "串", "管", "板", "排", "笼",
    "打", "小把", "大把", "小勺", "大勺", "小碗", "小个", "大个", "小撮", "汤勺", "大汤勺",
    "小汤勺", "大匙", "小匙", "捏", "圈", "株", "撮", "捆",
}
QTY_START_RE = re.compile(r"^(?:约|大约|大概)?\s*(?:\d|半|几|[一二两三四五六七八九十]|适量|少许|少量|若干)")


def fix_record(rec: dict) -> bool:
    changed = False
    ings = rec.get("ingredients_detail") or []
    for x in ings:
        nm = (x.get("name") or "").strip()
        amt = (x.get("amount") or "").strip()
        m = re.search(r"(\d+(?:\.\d+)?)$", nm)
        if m and (amt == "" or amt in BARE_UNITS or not QTY_START_RE.match(amt)):
            base = nm[:m.start()].strip()
            if base:
                x["name"] = base
                x["amount"] = (m.group(1) + amt) if amt else ""
                changed = True
    if changed or rec.get("ingredients") is None:
        lines = []
        for x in ings:
            nm = (x.get("name") or "").strip()
            amt = (x.get("amount") or "").strip()
            if not nm:
                continue
            if amt and QTY_START_RE.match(amt):
                lines.append((amt + nm).strip())
            else:
                lines.append(nm)
        rec["ingredients"] = lines
    return changed


def main():
    recs = []
    with gzip.open(DETAILS, "rt", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if fix_record(r):
                pass
            recs.append(r)
    n_changed = sum(1 for r in recs if any(
        (not re.search(r"\d+$", x["name"])) for x in (r.get("ingredients_detail") or [])))
    # 重新统计：有多少条明细被改写（用 fix 前快照不易，简单打印仍以数字结尾的 name）
    left = [(r["id"], x) for r in recs for x in (r.get("ingredients_detail") or [])
            if re.search(r"\d+$", x.get("name") or "")]
    with gzip.open(DETAILS, "wt", encoding="utf-8") as g:
        for r in recs:
            g.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"[fix] records={len(recs)} changed={n_changed} still_trailing_digit={len(left)}")
    if left:
        print("  sample left:", left[:10])


if __name__ == "__main__":
    main()
