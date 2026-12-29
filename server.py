#!/usr/bin/env python3
"""家宴 (jiayan) — 家庭聚会食谱应用

四个闭环：检索下厨房食谱 -> 提交食谱 -> 汇总全员食材 -> 采购清单。
零第三方依赖：Python 3.12 标准库 + SQLite；前端是 static/index.html 单文件。
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from datetime import datetime, date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

VERSION = "0.1.0"
ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("JIAYAN_DB", os.path.join(ROOT, "jiayan.db"))
CORPUS_PATH = os.environ.get(
    "JIAYAN_CORPUS", os.path.join(ROOT, "data", "xcf_recipes.jsonl.gz")
)
ENRICHED_PATH = os.environ.get(
    "JIAYAN_ENRICHED", os.path.join(ROOT, "data", "xcf_enriched.jsonl.gz")
)
FULL_MAP_PATH = os.environ.get(
    "JIAYAN_FULL_MAP", os.path.join(ROOT, "data", "full", "search.jsonl.gz")
)
FULL_DETAILS_PATH = os.environ.get(
    "JIAYAN_FULL_DETAILS", os.path.join(ROOT, "data", "full", "details.jsonl.gz")
)
FRESH_APPSEARCH = os.environ.get(
    "JIAYAN_FRESH_APPSEARCH", os.path.join(ROOT, "data", "fresh", "appsearch.jsonl.gz")
)
FRESH_CATALOG = os.environ.get(
    "JIAYAN_FRESH_CATALOG", os.path.join(ROOT, "data", "fresh", "catalog.txt")
)
FRESH_DETAILS = os.environ.get(
    "JIAYAN_FRESH_DETAILS", os.path.join(ROOT, "data", "fresh", "details_all.jsonl.gz")
)
FRESH_RANK = os.environ.get(
    "JIAYAN_FRESH_RANK", os.path.join(ROOT, "data", "fresh", "rank_cards.jsonl.gz")
)
STATIC_INDEX = os.path.join(ROOT, "static", "index.html")
STATIC_ADMIN = os.path.join(ROOT, "static", "admin.html")
STATIC_IMG_DIR = os.path.join(ROOT, "static", "img")
ADMIN_USER = os.environ.get("JIAYAN_ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("JIAYAN_ADMIN_PASS", "demo123")
HOST = os.environ.get("JIAYAN_HOST", "127.0.0.1")
PORT = int(os.environ.get("JIAYAN_PORT", "8101"))
MAX_BODY = 64 * 1024
MAX_UPLOAD_BODY = 8 * 1024 * 1024
MAX_LIMIT = 30
IMG_PATH_RE = re.compile(r"^/img/[A-Za-z0-9_./-]+$")


def _clean_img_path(v):
    """图片地址只允许站内 /img/... 路径；空串表示无图；不合法返回 None。"""
    s = str(v or "").strip()
    if not s:
        return ""
    if len(s) > 200 or ".." in s or not IMG_PATH_RE.match(s):
        return None
    return s

# ---------------------------------------------------------------------------
# 食材解析
# ---------------------------------------------------------------------------
MASS_UNITS = {"kg": 1000.0, "KG": 1000.0, "千克": 1000.0, "公斤": 1000.0,
              "g": 1.0, "G": 1.0, "克": 1.0, "斤": 500.0, "两": 50.0, "磅": 453.6,
              "mg": 0.001, "MG": 0.001, "毫克": 0.001}
VOLUME_UNITS = {"l": 1000.0, "L": 1000.0, "升": 1000.0, "ml": 1.0, "ML": 1.0,
                "毫升": 1.0, "分升": 100.0}
COUNT_UNITS = [
    "个", "只", "根", "片", "瓣", "块", "条", "颗", "粒", "把", "棵", "头", "枚",
    "张", "朵", "段", "节", "盒", "袋", "瓶", "罐", "听", "包", "杯", "碗", "勺",
    "汤匙", "茶匙", "匙", "滴", "团", "份", "支", "串", "管", "板", "排", "笼",
    "打", "小把", "大把", "小勺", "大勺", "小碗", "小个", "大个", "小撮",
    "汤勺", "大汤勺", "小汤勺", "大匙", "小匙", "捏", "圈", "株", "撮", "捆",
    "茶勺", "瓷勺", "盎司",
    "小块", "大块", "小段", "大段", "小根", "大根", "小朵", "大朵", "大片", "小片",
    "小条", "大条", "小颗", "大颗", "小片", "小撮",
]
# 同义计数单位归一：1 汤匙 == 1 大勺 == 1 勺；茶匙 == 小勺；只→个；粒→颗；大小X→X
UNIT_ALIAS = {
    "汤勺": "勺", "汤匙": "勺", "大勺": "勺", "大汤勺": "勺", "大匙": "勺", "瓷勺": "勺",
    "茶匙": "小勺", "茶勺": "小勺", "小汤勺": "小勺", "小匙": "小勺",
    "只": "个", "粒": "颗",
    "小块": "块", "大块": "块", "小段": "段", "大段": "段", "小根": "根", "大根": "根",
    "小朵": "朵", "大朵": "朵", "大片": "片", "小片": "片", "小条": "条", "大条": "条",
    "小颗": "颗", "大颗": "颗", "小把": "把", "大把": "把", "小碗": "碗", "小个": "个",
    "大个": "个",
}
EN_UNIT_SUBS = [
    (re.compile(r"(?i)teaspoons?|tsp\.?"), "茶匙"),
    (re.compile(r"(?i)tablespoons?|tbsp\.?"), "汤匙"),
    (re.compile(r"(?i)cups?"), "杯"),
    (re.compile(r"(?i)grams?"), "克"),
    (re.compile(r"(?i)ounces?|oz\.?"), "盎司"),
]
ALL_UNITS = sorted(set(MASS_UNITS) | set(VOLUME_UNITS) | set(COUNT_UNITS),
                   key=len, reverse=True)
UNIT_PAT = "|".join(re.escape(u) for u in ALL_UNITS)

CN_NUM_PAT = (
    r"[一二三四五六七八九]百[零一二三四五六七八九十]*"
    r"|[一二三四五六七八九]?十[一二三四五六七八九]?"
    r"|[一二三四五六七八九]{2}"
    r"|[半几一二三四五六七八九两]"
)
NUM_PAT = (
    r"\d+(?:\.\d+)?\s*[-~到至、或一]\s*\d+(?:\.\d+)?"
    r"|\d+/\d+"
    r"|\d+(?:\.\d+)?"
    r"|" + CN_NUM_PAT
)
LEAD_RE = re.compile(
    r"^(?:约|大约|大概|差不多|需|需要)?\s*(" + NUM_PAT + r")\s*(" + UNIT_PAT + r")\s*(.*)$"
)
TAIL_RE = re.compile(
    r"^(.*?)\s*(" + NUM_PAT + r")\s*(" + UNIT_PAT + r")$"
)
QUAL_RE = re.compile(r"(适量|少许|少量|若干|酌情|一点|随意|按需|看个人|按口味)")
SECTION_RE = re.compile(r"^[【\[].*[】\]]$")
PAREN_RE = re.compile(r"[（(]([^（）()]*)[）)]")
_UNIT_HEAD_RE = re.compile(r"^(" + UNIT_PAT + r")\s*(.+)$")
CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
            "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_num(s: str) -> float | None:
    if s in CN_DIGIT:
        return float(CN_DIGIT[s])
    if s == "半":
        return 0.5
    if s == "几":
        return 3.0  # 模糊量：按 3 份估算
    if len(s) == 2 and s[0] in CN_DIGIT and s[1] in CN_DIGIT:
        return float(max(CN_DIGIT[s[0]], CN_DIGIT[s[1]]))  # 「三四颗」按上限 4 估
    if "百" in s:
        a, _, b = s.partition("百")
        base = CN_DIGIT.get(a, 1) * 100
        if not b:
            return float(base)
        return float(base) + (_cn_to_num(b.replace("零", "")) or 0)
    if "十" in s:
        a, _, b = s.partition("十")
        tens = CN_DIGIT.get(a, 1) if a else 1
        ones = CN_DIGIT.get(b, 0) if b else 0
        if a and a not in CN_DIGIT:
            return None
        if b and b not in CN_DIGIT:
            return None
        return float(tens * 10 + ones)
    return None


def _num_value(tok: str) -> float | None:
    tok = tok.strip()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*[-~到至、或一]\s*(\d+(?:\.\d+)?)$", tok)
    if m:
        # 区间取上限：采购宁多勿少
        return float(m.group(2))
    m = re.match(r"^(\d+)/(\d+)$", tok)
    if m and float(m.group(2)) != 0:
        return float(m.group(1)) / float(m.group(2))
    if re.match(r"^\d+(?:\.\d+)?$", tok):
        return float(tok)
    return _cn_to_num(tok)


def _clean_name(s: str) -> str:
    s = re.sub(r"\s+", "", s)
    s = s.strip("，,。.;；:：、-—_ 　")
    s = re.sub(r"^(的|新鲜|优质|上好|精选)", "", s)
    s = re.sub(r"^(左右|上下|以内|以下)", "", s)
    s = s.strip("，,。.;；:：、 ")
    return s


def parse_ingredient(raw: str) -> dict | None:
    """把一条自由文本食材解析为 {raw, name, basis, qty, unit, note}。

    basis: 'mass' | 'vol' | 'u:<单位>' | 'qual'
    返回 None 表示是分节标题（如「【烫种】」），不计入食材。
    """
    raw = (raw or "").strip()
    if not raw:
        return None
    lines = [x.strip() for x in raw.splitlines() if x.strip()]
    if len(lines) > 1:
        raw = " ".join(lines)
    if SECTION_RE.match(raw):
        return None
    if len(raw) <= 8 and raw.rstrip(":：").endswith(("料", "汁", "部分", "组", "皮", "馅")) and raw.endswith(("：", ":")):
        return None

    note_parts = PAREN_RE.findall(raw)
    body = PAREN_RE.sub(" ", raw)
    body = body.replace("\u3000", " ").strip()
    body = re.sub(r"^各\s*", "", body)  # 「各10克葱姜蒜」->「10克葱姜蒜」
    for rx, rep in EN_UNIT_SUBS:
        body = rx.sub(rep, body)
    body = re.sub(r"\s+", " ", body)
    note = "；".join(p.strip() for p in note_parts if p.strip())[:60]

    # 1) 适量/少许 等模糊量
    if QUAL_RE.search(body):
        name = QUAL_RE.sub("", body)
        name = _clean_name(name)
        if not name:
            name = _clean_name(PAREN_RE.sub("", raw))
        if not name:
            return None
        return {"raw": raw, "name": name, "basis": "qual", "qty": None,
                "unit": "", "note": note}

    # 2) 前置数量：500克五花肉 / 2个番茄 / 两片姜
    m = LEAD_RE.match(body)
    if m:
        num_tok, unit, rest = m.group(1), m.group(2), m.group(3)
        qty = _num_value(num_tok)
        # 「一勺半老抽」→ 1.5 勺
        if qty is not None and rest.startswith("半") and len(rest) > 1:
            qty += 0.5
            rest = rest[1:]
        name = _clean_name(rest)
        if qty is not None and name:
            return _mk_parsed(raw, name, qty, unit, note)
        # 数字后无菜名（如「500克」）→ 回退为原名

    # 3) 后置数量：五花肉 500克 / 盐 3克
    m = TAIL_RE.match(body)
    if m:
        rest, num_tok, unit = m.group(1), m.group(2), m.group(3)
        qty = _num_value(num_tok)
        name = _clean_name(rest)
        if qty is not None and name:
            return _mk_parsed(raw, name, qty, unit, note)

    # 3.5) 语料丢了数字只剩单位：克盐 / 片姜 / 勺生抽 / 个鸡蛋 -> 按「适量」处理并去掉单位首字
    m = _UNIT_HEAD_RE.match(body)
    if m:
        rest = m.group(2).strip()
        rest = _clean_name(rest)
        if rest and len(rest) >= 1 and not re.match(r"^[的之]", rest):
            return {"raw": raw, "name": rest, "basis": "qual", "qty": None,
                    "unit": "", "note": note}

    # 4) 无数量：按需
    name = _clean_name(body) or _clean_name(raw)
    if not name:
        return None
    return {"raw": raw, "name": name, "basis": "qual", "qty": None,
            "unit": "", "note": note}


def _mk_parsed(raw: str, name: str, qty: float, unit: str, note: str) -> dict:
    if unit in MASS_UNITS:
        return {"raw": raw, "name": name, "basis": "mass",
                "qty": qty * MASS_UNITS[unit], "unit": "g", "note": note}
    if unit in VOLUME_UNITS:
        return {"raw": raw, "name": name, "basis": "vol",
                "qty": qty * VOLUME_UNITS[unit], "unit": "ml", "note": note}
    unit = UNIT_ALIAS.get(unit, unit)
    return {"raw": raw, "name": name, "basis": "u:" + unit,
            "qty": qty, "unit": unit, "note": note}


_SPLIT_NAME_RE = re.compile(r"[，,、/／＋+&\s]+")

# 明显同物异名 -> 统一名（只在汇总层生效，详情页仍显示原文）
NAME_ALIAS = {
    "食盐": "盐", "精盐": "盐",
    "糖": "白糖", "砂糖": "白糖", "白砂糖": "白糖", "细砂糖": "白糖", "绵白糖": "白糖",
    "油": "食用油", "植物油": "食用油", "色拉油": "食用油",
    "大蒜": "蒜", "蒜头": "蒜", "蒜瓣": "蒜", "蒜子": "蒜", "蒜蓉": "蒜", "蒜末": "蒜", "蒜泥": "蒜",
    "生姜": "姜", "姜片": "姜", "老姜": "姜", "姜丝": "姜", "姜末": "姜",
    "小葱": "葱", "香葱": "葱", "葱花": "葱", "葱末": "葱", "葱段": "葱", "葱丝": "葱",
    "土鸡蛋": "鸡蛋", "柴鸡蛋": "鸡蛋",
    "番茄": "番茄", "西红柿": "番茄",
    "马铃薯": "土豆", "地瓜": "红薯",
    "包菜": "包菜", "圆白菜": "包菜", "卷心菜": "包菜", "甘蓝": "包菜",
    "花菜": "菜花", "菜花": "菜花",
    "生粉": "淀粉", "玉米淀粉": "淀粉",
    "芝麻油": "香油", "麻油": "香油",
    "熟白芝麻": "白芝麻", "熟芝麻": "白芝麻",
    "鸡翅中": "鸡翅", "鸡中翅": "鸡翅",
    "番茄沙司": "番茄酱",
    "红枣": "红枣", "大枣": "红枣",
    "花生": "花生", "花生米": "花生",
    "枸杞子": "枸杞",
    "香菜": "香菜", "芫荽": "香菜",
    "辣椒干": "干辣椒",
}


def _canonical_name(name: str) -> str:
    return NAME_ALIAS.get(name, name)


COMBO_NAMES = {
    "葱姜蒜": ("葱", "姜", "蒜"), "葱姜": ("葱", "姜"),
    "姜蒜": ("姜", "蒜"), "葱蒜": ("葱", "蒜"),
}
_PROSE_RE = re.compile(
    r"(可以|也可|不放|根据|按个人|随意|视情况|喜欢|看个人|配方|以下|以上|tips|好好看|"
    r"答应我|看最后|见最后|如果|或者|点缀|不需要|准备|说明|备注|适量|少许|少量|若干|步骤|"
    r"酌情|按需|用量|就够了|按我的|人量)")
_JUNK_CHARS_RE = re.compile(r"[#👇🍵🥔🧸ྀི❗️‼️~～]")


def _split_ingredient_name(name: str) -> list[str]:
    """「生抽，老抽，料酒」这类合写食材拆成单项；保留原顺序去重。"""
    out = []
    for piece in _SPLIT_NAME_RE.split(name or ""):
        piece = re.sub(r"(各|等|类)$", "", piece.strip()).strip()
        if re.search(r"[\d０-９]+$", piece) and re.sub(r"[\d０-９]+$", "", piece).strip():
            piece = re.sub(r"[\d０-９]+$", "", piece).strip()  # 「盐4」「生抽1」→ 盐 / 生抽
        if (not piece or len(piece) > 12 or _PROSE_RE.search(piece)
                or _JUNK_CHARS_RE.search(piece)):
            continue
        for one in COMBO_NAMES.get(piece, (piece,)):
            one = _canonical_name(one)
            if one and one not in out:
                out.append(one)
    return out


def parse_ingredient_parts(raw: str) -> list[dict]:
    p = parse_ingredient(raw)
    if p is None:
        return []
    return [dict(p, name=nm) for nm in _split_ingredient_name(p["name"])]


# ---------------------------------------------------------------------------
# 食材分类（最长关键词优先）
# ---------------------------------------------------------------------------
CATEGORY_ORDER = ["肉蛋", "水产", "蔬菜菌菇", "水果", "主食豆制品", "调料干货", "其他"]
_CAT_WORDS: list[tuple[str, str]] = []


def _add_cat(cat: str, words: str):
    for w in words.split():
        _CAT_WORDS.append((w, cat))


_add_cat("调料干货", """
生抽 老抽 酱油 蚝油 蒸鱼豉油 鱼露 醋 陈醋 香醋 米醋 白醋 盐 食盐 糖 白糖 冰糖 红糖
绵白糖 蜂蜜 料酒 黄酒 米酒 白酒 啤酒 食用油 橄榄油 香油 芝麻油 花生油 菜籽油 玉米油
花椒 麻椒 八角 桂皮 香叶 小茴香 孜然 丁香 草果 胡椒 胡椒粉 白胡椒粉 黑胡椒 辣椒粉
辣椒面 豆瓣酱 郫县豆瓣 甜面酱 黄豆酱 番茄酱 番茄沙司 沙茶酱 芝麻酱 花生酱 辣酱
辣椒酱 剁椒 豆豉 腐乳 味精 鸡精 鸡粉 淀粉 生粉 玉米淀粉 土豆淀粉 红薯淀粉 小苏打
泡打粉 酵母 食用碱 碱面 咖喱 咖喱块 五香粉 十三香 椒盐 白芝麻 黑芝麻 熟芝麻 芥末
陈皮 白芷 枸杞 红枣 桂圆 莲子 百合 花生 核桃 腰果 杏仁 松子 葡萄干 香草 迷迭香
罗勒 百里香 泡椒 豆蔻 良姜 山奈 草寇 栀子 红糖 麦芽糖 糖浆 炼乳 腐乳汁 卤料 卤水
火锅底料 老干妈 甜面酱 柱侯酱 海鲜酱 排骨酱 叉烧酱
""")
_add_cat("水产", """
鲈鱼 鲫鱼 草鱼 鲤鱼 带鱼 黄花鱼 三文鱼 鳕鱼 龙利鱼 巴沙鱼 鲳鱼 鲅鱼 多宝鱼 鲢鱼
鱼 虾 虾仁 虾皮 虾米 海米 蟹 蛤 花蛤 蛏 蚝 牡蛎 扇贝 鱿鱼 墨鱼 章鱼 海参 鲍鱼
海带 紫菜 裙带菜 螺 泥鳅 黄鳝 鱼丸 虾滑 鱼豆腐 鱼头 鱼腩 鱼片 小龙虾 田螺 淡菜
""")
_add_cat("水果", """
水果 苹果 香蕉 橙 橘子 柠檬 梨 桃 葡萄 草莓 蓝莓 芒果 菠萝 西瓜 哈密瓜 猕猴桃
火龙果 牛油果 枣 圣女果 樱桃 荔枝 龙眼 柚子 石榴 山楂 枇杷 杨梅 柿子 无花果 椰子
百香果 木瓜 桑葚 蔓越莓 提子 车厘子 金桔 砂糖橘
""")
_add_cat("蔬菜菌菇", """
西红柿 番茄 胡萝卜 白萝卜 青萝卜 土豆 马铃薯 洋葱 大葱 小葱 香葱 葱 姜 蒜 蒜苗
蒜苔 韭菜 韭黄 茄子 青椒 尖椒 彩椒 甜椒 辣椒 杭椒 线椒 小米椒 黄瓜 冬瓜 南瓜 丝瓜
苦瓜 西葫芦 佛手瓜 白菜 娃娃菜 包菜 卷心菜 生菜 油麦菜 菠菜 油菜 青菜 小白菜 空心菜
苋菜 茼蒿 芹菜 西芹 香菜 西兰花 菜花 花菜 芦笋 莴笋 笋 藕 莲藕 山药 芋头 红薯 紫薯
豆芽 豌豆 四季豆 豆角 豇豆 毛豆 荷兰豆 扁豆 秋葵 蘑菇 香菇 金针菇 杏鲍菇 平菇 口蘑
木耳 银耳 玉米 马蹄 荸荠 菱角 折耳根 鱼腥草 香椿 荠菜 萝卜 菜心 芥蓝 芥菜 土豆
豌豆尖 芽菜 冬笋 春笋 腐乳叶 紫甘蓝 苤蓝 莴苣 蒜黄 大白菜 圆白菜 白菜心 萝卜干
""")
_add_cat("肉蛋", """
五花肉 猪蹄 猪排 排骨 里脊 猪肝 猪肚 猪血 猪肉 肉末 肉馅 培根 火腿 腊肉 香肠
午餐肉 牛肉 牛腩 牛排 牛腱 牛筋 牛肚 牛百叶 羊肉 羊排 羊腿 鸡肉 鸡翅 鸡腿 鸡胸
鸡爪 鸡胗 鸡骨架 鸡全腿 鸭肉 鸭腿 鸭翅 鸭脖 鹅 兔 肉 蛋 鹌鹑蛋 皮蛋 咸鸭蛋 蛋黄
蛋白 鸡蛋 鸭蛋 鸡 鸭 猪 牛 羊 火腿肠 腊肠 肉丸 肉松 肉片 肉丝 肉块 肉丁 梅肉
猪颈肉 梅花肉 二刀肉 前腿肉 后腿肉 猪里脊 牛里脊 肥牛 羊肉卷 牛肉卷 脆骨
""")
_add_cat("主食豆制品", """
米饭 大米 糯米 小米 黑米 糙米 面粉 高筋面粉 低筋面粉 中筋面粉 面条 挂面 意面 粉丝
粉条 米粉 河粉 年糕 馒头 花卷 包子 饺子皮 馄饨皮 春卷皮 面包 吐司 燕麦 藜麦 红豆
绿豆 黑豆 黄豆 豆腐 嫩豆腐 老豆腐 内酯豆腐 豆干 香干 豆皮 千张 豆泡 油豆腐 腐竹
豆浆 淀粉 饺子 馄饨 汤圆 元宵 粽子 河粉 乌冬面 荞麦面 全麦面包 吐司片 豆腐脑
""")
_CAT_WORDS.sort(key=lambda kv: len(kv[0]), reverse=True)


def classify(name: str) -> str:
    for w, cat in _CAT_WORDS:
        if w in name:
            return cat
    return "其他"


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------
def _fmt_qty(basis: str, qty: float, unit: str) -> str:
    if basis == "qual":
        return "适量"
    if basis == "mass":
        if qty >= 1000:
            return f"{round(qty / 1000, 3):g} kg"
        return f"{round(qty, 1):g} g"
    if basis == "vol":
        if qty >= 1000:
            return f"{round(qty / 1000, 3):g} L"
        return f"{round(qty, 1):g} ml"
    return f"{round(qty, 2):g} {unit}"


def aggregate_dishes(dishes: list[dict]) -> dict:
    """按「食材名」合并：合写拆分、斤/两/kg 归一、计数同单位相加、「适量/少量」并入同一食材。"""
    items: dict[str, dict] = {}
    raw_lines = 0
    for d in dishes:
        servings = float(d.get("servings") or 1)
        if servings <= 0:
            servings = 1
        for line in d.get("ingredients", []):
            parts = parse_ingredient_parts(line)
            if not parts:
                continue
            raw_lines += 1
            for p in parts:
                name = p["name"]
                it = items.get(name)
                if it is None:
                    it = items[name] = {
                        "key": name, "name": name, "category": classify(name),
                        "parts": {}, "has_qual": False, "breakdown": [],
                    }
                basis = p["basis"]
                if basis == "qual" or p["qty"] is None:
                    it["has_qual"] = True
                    contrib = "适量"
                else:
                    qty = p["qty"] * servings
                    it["parts"][basis] = it["parts"].get(basis, 0.0) + qty
                    contrib = _fmt_qty(basis, qty, p["unit"])
                it["breakdown"].append({
                    "dish": d["name"], "raw": p["raw"], "servings": servings,
                    "contribution": contrib, "note": p.get("note") or "",
                })
    out = []
    for it in items.values():
        parts = it.pop("parts")
        texts = []
        if "mass" in parts:
            texts.append(_fmt_qty("mass", parts["mass"], ""))
        if "vol" in parts:
            texts.append(_fmt_qty("vol", parts["vol"], ""))
        for b, q in parts.items():
            if b in ("mass", "vol"):
                continue
            texts.append(_fmt_qty(b, q, b[2:]))
        if it["has_qual"]:
            texts.append("适量")
        it["qty_text"] = " + ".join(texts) if texts else "适量"
        out.append(it)
    out.sort(key=lambda x: (CATEGORY_ORDER.index(x["category"]), x["name"]))
    return {"items": out, "stats": {"dishes": len(dishes), "raw_lines": raw_lines,
                                    "items": len(out)}}


# ---------------------------------------------------------------------------
# 数据库
# ---------------------------------------------------------------------------
SQLITE_TIMEOUT_S = 30
SQLITE_BUSY_TIMEOUT_MS = 30000
SQLITE_BUSY_MAX_RETRIES = 3
SQLITE_BUSY_RETRY_DELAY_S = 0.05


def _is_busy_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


class _RetryConnection(sqlite3.Connection):
    """SQLITE_BUSY/LOCKED 有限重试（最多 3 次）连接；每次执行仍保持自动提交语义。"""

    def _run_with_retry(self, fn, *args):
        for attempt in range(SQLITE_BUSY_MAX_RETRIES + 1):
            try:
                return fn(*args)
            except sqlite3.OperationalError as exc:
                if attempt >= SQLITE_BUSY_MAX_RETRIES or not _is_busy_error(exc):
                    raise
                time.sleep(SQLITE_BUSY_RETRY_DELAY_S * (attempt + 1))

    def execute(self, sql, parameters=(), /):
        return self._run_with_retry(super().execute, sql, parameters)

    def executemany(self, sql, seq_of_parameters, /):
        return self._run_with_retry(super().executemany, sql, seq_of_parameters)

    def executescript(self, sql_script, /):
        return self._run_with_retry(super().executescript, sql_script)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=SQLITE_TIMEOUT_S, factory=_RetryConnection)
    conn.row_factory = sqlite3.Row
    # 自动提交：单条写立即落盘，异常时绝不会留下长期未提交事务把整个库锁死
    conn.isolation_level = None
    # busy_timeout 必须是第一条 PRAGMA；WAL 只在启动 init_db 时切换一次，避免每连接抢写锁
    conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS recipes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL DEFAULT 'local',
  name TEXT NOT NULL,
  dish TEXT DEFAULT '',
  description TEXT DEFAULT '',
  author TEXT DEFAULT '',
  ingredients TEXT NOT NULL,
  steps TEXT NOT NULL,
  search_blob TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  xcf_id TEXT,
  image TEXT DEFAULT '',
  detail_json TEXT,
  adapted_from INTEGER,
  owner_uid TEXT,
  owner_event_id INTEGER,
  heat REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_recipes_source ON recipes(source);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  date TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  owner_uid TEXT,
  invite_token TEXT
);
CREATE TABLE IF NOT EXISTS event_members (
  event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  uid TEXT NOT NULL,
  nickname TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member',
  joined_at TEXT NOT NULL,
  PRIMARY KEY (event_id, uid)
);
CREATE TABLE IF NOT EXISTS event_dishes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  recipe_id INTEGER NOT NULL REFERENCES recipes(id),
  servings REAL NOT NULL DEFAULT 1,
  added_by TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  sort_order INTEGER,
  UNIQUE(event_id, recipe_id)
);
CREATE TABLE IF NOT EXISTS shopping_checks (
  event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  item_key TEXT NOT NULL,
  checked INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (event_id, item_key)
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS app_search (
  q TEXT PRIMARY KEY,
  ids TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS visitors (
  uid TEXT PRIMARY KEY,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  last_ip TEXT DEFAULT '',
  last_ua TEXT DEFAULT '',
  nickname TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  uid TEXT DEFAULT '',
  nickname TEXT DEFAULT '',
  action TEXT NOT NULL,
  event_id INTEGER,
  detail TEXT DEFAULT '',
  ip TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_uid ON audit_log(uid);
CREATE INDEX IF NOT EXISTS idx_audit_event ON audit_log(event_id);
CREATE TABLE IF NOT EXISTS admin_sessions (
  token TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
  uid TEXT PRIMARY KEY,
  nickname TEXT NOT NULL,
  nickname_key TEXT NOT NULL UNIQUE,
  salt TEXT NOT NULL,
  pwd_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  last_login_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_accounts_nickname_key ON accounts(nickname_key);
CREATE TABLE IF NOT EXISTS search_docs (
  id INTEGER PRIMARY KEY,
  source TEXT,
  name_l TEXT,
  dish_l TEXT,
  ings_l TEXT,
  heat REAL DEFAULT 0,
  rating REAL DEFAULT 0,
  owner_event_id INTEGER,
  has_detail INTEGER DEFAULT 0
);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def import_corpus(conn: sqlite3.Connection, path: str) -> int:
    if not path or not os.path.exists(path):
        return 0
    n = 0
    rows = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            name = str(r.get("name") or "").strip()
            ings = r.get("ings") or []
            steps = r.get("steps") or []
            if not name or not ings or not steps:
                continue
            ings_j = json.dumps(ings, ensure_ascii=False)
            steps_j = json.dumps(steps, ensure_ascii=False)
            dish = str(r.get("dish") or "")
            blob = (name + " " + dish + " " + " ".join(ings) + " " +
                    " ".join(steps)).lower()[:4000]
            rows.append((name, dish, str(r.get("desc") or ""), str(r.get("author") or ""),
                         ings_j, steps_j, blob, _now()))
            n += 1
            if len(rows) >= 500:
                conn.executemany(
                    "INSERT INTO recipes(source,name,dish,description,author,ingredients,steps,search_blob,created_at)"
                    " VALUES('xcf',?,?,?,?,?,?,?,?)", rows)
                rows.clear()
    if rows:
        conn.executemany(
            "INSERT INTO recipes(source,name,dish,description,author,ingredients,steps,search_blob,created_at)"
            " VALUES('xcf',?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    return n


def _migrate(conn: sqlite3.Connection):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(recipes)")}
    for col, ddl in (("xcf_id", "TEXT"), ("image", "TEXT DEFAULT ''"), ("detail_json", "TEXT"),
                     ("adapted_from", "INTEGER"), ("owner_uid", "TEXT"),
                     ("owner_event_id", "INTEGER"), ("heat", "REAL DEFAULT 0")):
        if col not in cols:
            conn.execute(f"ALTER TABLE recipes ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recipes_heat ON recipes(heat DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recipes_xcf_heat"
                 " ON recipes(source, heat DESC, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recipes_owner_uid ON recipes(owner_uid)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recipes_owner_event ON recipes(owner_event_id)")
    edcols = {r[1] for r in conn.execute("PRAGMA table_info(event_dishes)")}
    if "sort_order" not in edcols:
        conn.execute("ALTER TABLE event_dishes ADD COLUMN sort_order INTEGER")
    conn.execute("UPDATE event_dishes SET sort_order=id WHERE sort_order IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_event_dishes_order"
                 " ON event_dishes(event_id, sort_order, id)")
    dcols = {r[1] for r in conn.execute("PRAGMA table_info(search_docs)")}
    if dcols and "has_detail" not in dcols:
        conn.execute("ALTER TABLE search_docs ADD COLUMN has_detail INTEGER DEFAULT 0")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_members_uid ON event_members(uid)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts)")
    ecols = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    for col, ddl in (("owner_uid", "TEXT"), ("invite_token", "TEXT")):
        if col not in ecols:
            conn.execute(f"ALTER TABLE events ADD COLUMN {col} {ddl}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_events_invite_token"
                 " ON events(invite_token)")
    # 给旧家宴补邀请 token（旧数据无归属，只能凭邀请链接加入）
    for r in conn.execute("SELECT id FROM events WHERE invite_token IS NULL OR invite_token=''").fetchall():
        conn.execute("UPDATE events SET invite_token=? WHERE id=?",
                     (secrets.token_urlsafe(9), r["id"]))
    # 回填访客表：把早于管理后台就存在的成员/投稿人补进 visitors
    conn.execute(
        "INSERT INTO visitors(uid, first_seen, last_seen, last_ip, last_ua, nickname)"
        " SELECT uid, MIN(joined_at), MAX(joined_at), '', '', MAX(nickname)"
        " FROM event_members GROUP BY uid"
        " ON CONFLICT(uid) DO UPDATE SET"
        " first_seen=CASE WHEN excluded.first_seen < visitors.first_seen"
        "   THEN excluded.first_seen ELSE visitors.first_seen END,"
        " last_seen=CASE WHEN excluded.last_seen > visitors.last_seen"
        "   THEN excluded.last_seen ELSE visitors.last_seen END,"
        " nickname=CASE WHEN visitors.nickname='' THEN excluded.nickname"
        "   ELSE visitors.nickname END")
    conn.execute(
        "INSERT OR IGNORE INTO visitors(uid, first_seen, last_seen, last_ip, last_ua, nickname)"
        " SELECT owner_uid, MIN(created_at), MAX(created_at), '', '', MAX(author)"
        " FROM recipes WHERE owner_uid IS NOT NULL AND owner_uid!='' GROUP BY owner_uid")
    # 一次性回填：管理后台之前发生的创建/加入/加菜 补成历史操作记录
    if not conn.execute("SELECT 1 FROM meta WHERE k='audit_backfill_v1'").fetchone():
        for m in conn.execute(
                "SELECT m.event_id, m.uid, m.nickname, m.role, m.joined_at, e.name"
                " FROM event_members m JOIN events e ON e.id=m.event_id").fetchall():
            act = "event_create" if m["role"] == "owner" else "event_join"
            conn.execute(
                "INSERT INTO audit_log(ts,uid,nickname,action,event_id,detail,ip)"
                " VALUES(?,?,?,?,?,?,?)",
                (m["joined_at"], m["uid"], m["nickname"], act, m["event_id"],
                 f"历史回填：{'创建' if m['role'] == 'owner' else '加入'}家宴「{m['name']}」", ""))
        for d in conn.execute(
                "SELECT d.event_id, d.added_by, d.servings, d.created_at, r.name"
                " FROM event_dishes d JOIN recipes r ON r.id=d.recipe_id").fetchall():
            conn.execute(
                "INSERT INTO audit_log(ts,uid,nickname,action,event_id,detail,ip)"
                " VALUES(?,?,?,?,?,?,?)",
                (d["created_at"], "", d["added_by"] or "", "dish_add", d["event_id"],
                 f"历史回填：加入「{d['name']}」×{float(d['servings']):g} 份", ""))
        conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('audit_backfill_v1','1')")
    # xcf_id 允许多个同名语料条目共用同一份下厨房详情（全量图文后不再唯一）
    conn.execute("DROP INDEX IF EXISTS idx_recipes_xcf_id")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recipes_xcf_id_nu ON recipes(xcf_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recipes_name ON recipes(name)")


def import_enriched(conn: sqlite3.Connection, path: str) -> int:
    """把采集到的下厨房图文详情（data/xcf_enriched.jsonl.gz）导入 recipes。幂等。"""
    if not path or not os.path.exists(path):
        return 0
    opener = gzip.open if path.endswith(".gz") else open
    n_new = 0
    with opener(path, "rt", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            rid = str(r.get("id") or "").strip()
            name = str(r.get("name") or "").strip()
            ings = r.get("ingredients") or []
            steps = r.get("steps") or []
            if not rid or not name or not ings or not steps:
                continue
            if conn.execute("SELECT 1 FROM recipes WHERE xcf_id=?", (rid,)).fetchone():
                continue
            cats = r.get("categories") or []
            dish = str(cats[0]) if cats else ""
            blob = " ".join([name, dish, str(r.get("author") or ""), r.get("desc") or "",
                             " ".join(ings), " ".join(steps),
                             " ".join(r.get("labels") or [])]).lower()[:6000]
            conn.execute(
                "INSERT INTO recipes(source,name,dish,description,author,ingredients,steps,"
                "search_blob,created_at,xcf_id,image,detail_json)"
                " VALUES('xcf',?,?,?,?,?,?,?,?,?,?,?)",
                (name, dish, (r.get("desc") or "")[:2000], str(r.get("author") or ""),
                 json.dumps(ings, ensure_ascii=False), json.dumps(steps, ensure_ascii=False),
                 blob, _now(), rid, r.get("cover") or "", json.dumps(r, ensure_ascii=False)))
            n_new += 1
    conn.commit()
    if n_new:
        _rebuild_search_docs(conn)
        _invalidate_cache()
    return n_new


def import_full_details(conn: sqlite3.Connection, map_path: str, details_path: str) -> int:
    """全量图文挂载：按菜名把 data/full 的匹配结果/详情写到每条语料菜谱上。幂等（meta 标记）。"""
    if not (map_path and details_path and os.path.exists(map_path) and os.path.exists(details_path)):
        return 0
    row = conn.execute("SELECT v FROM meta WHERE k='full_imported_v1'").fetchone()
    if row and row["v"] == "1":
        return 0
    t0 = time.time()
    def _open(path):
        return gzip.open(path, "rt", encoding="utf-8") if path.endswith(".gz") \
            else open(path, encoding="utf-8")
    mapping = {}
    with _open(map_path) as f:
        for line in f:
            try:
                m = json.loads(line)
                mapping[m["q"]] = m
            except Exception:
                continue
    details = {}
    with _open(details_path) as f:
        for line in f:
            try:
                r = json.loads(line)
                details[str(r["id"])] = r
            except Exception:
                continue
    # 清掉旧版 700 条独立图文条目（未被家宴引用的），统一挂到语料条目上
    conn.execute("DELETE FROM recipes WHERE xcf_id IS NOT NULL"
                 " AND id NOT IN (SELECT recipe_id FROM event_dishes)")
    rows = conn.execute(
        "SELECT id, name, description FROM recipes WHERE source='xcf' AND xcf_id IS NULL").fetchall()
    n_ok = n_exact = n_none = 0
    for r in rows:
        m = mapping.get(r["name"])
        if not m:
            n_none += 1
            continue
        rec = details.get(str(m.get("id")))
        used_id = str(m.get("id"))
        match_kind = m.get("match")
        if not rec:
            # 主匹配的菜谱已下架/缺失时，回退到候选里的其它 id
            for cid, _nm in (m.get("cands") or []):
                if str(cid) in details:
                    rec = details[str(cid)]
                    used_id = str(cid)
                    match_kind = "fallback"
                    break
        if not rec:
            n_none += 1
            continue
        detail = dict(rec)
        detail["_match"] = match_kind
        detail["_matched_for"] = r["name"]
        desc = r["description"] if (r["description"] or "").strip() else (rec.get("desc") or "")[:2000]
        conn.execute(
            "UPDATE recipes SET xcf_id=?, image=?, detail_json=?, author=?, description=?"
            " WHERE id=?",
            (used_id, rec.get("cover") or "",
             json.dumps(detail, ensure_ascii=False),
             (rec.get("author") or "")[:40], desc, r["id"]))
        n_ok += 1
        if match_kind in ("exact", "loose"):
            n_exact += 1
    conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('full_imported_v1','1')")
    conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('full_imported_stats',?)",
                 (json.dumps({"updated": n_ok, "exact": n_exact, "none": n_none,
                              "mapping": len(mapping), "details": len(details)}),))
    conn.commit()
    _rebuild_search_docs(conn)
    _invalidate_cache()
    print(f"[jiayan] full details attached: updated={n_ok} exact={n_exact} none={n_none}"
          f" mapping={len(mapping)} details={len(details)} in {time.time()-t0:.2f}s", flush=True)
    return n_ok


def _open_text(path: str):
    return gzip.open(path, "rt", encoding="utf-8") if path.endswith(".gz") else \
        open(path, encoding="utf-8")


def _count_num(v) -> float:
    """把「21835」「1.2万」之类热度值转成数字。"""
    if v is None:
        return 0.0
    s = str(v).strip()
    if not s:
        return 0.0
    m = re.match(r"^([\d.]+)\s*万", s)
    if m:
        try:
            return float(m.group(1)) * 10000
        except Exception:
            return 0.0
    m = re.match(r"^([\d.]+)", s)
    try:
        return float(m.group(1)) if m else 0.0
    except Exception:
        return 0.0


def import_fresh_catalog(conn: sqlite3.Connection, appsearch_path=None, catalog_path=None,
                         details_path=None, rank_path=None, force: bool = False) -> int:
    """用一次性抓取的「下厨房 App 搜索快照 + 详情」重建离线菜谱目录（一个下厨房菜谱一条）。

    - recipes: 清掉旧的下厨房行，按 catalog 重建（保留 source='local' 家人投稿）
    - event_dishes: 按 xcf_id 迁移引用，家宴菜单不丢
    - app_search: 查询词 → 下厨房 App 搜索前 20 名（已过滤为目录内 id，保持原顺序）
    运行期家宴只查这张本地表，绝不调用线上接口。
    """
    appsearch_path = appsearch_path or FRESH_APPSEARCH
    catalog_path = catalog_path or FRESH_CATALOG
    details_path = details_path or FRESH_DETAILS
    rank_path = FRESH_RANK if rank_path is None else rank_path
    if not (appsearch_path and catalog_path and details_path and
            os.path.exists(appsearch_path) and os.path.exists(catalog_path) and
            os.path.exists(details_path)):
        return 0
    if not force:
        row = conn.execute("SELECT v FROM meta WHERE k='fresh_catalog_v1'").fetchone()
        if row and row["v"] == "1":
            return 0
    t0 = time.time()
    details = {}
    with _open_text(details_path) as f:
        for line in f:
            try:
                r = json.loads(line)
                details[str(r["id"])] = r
            except Exception:
                continue
    with open(catalog_path, encoding="utf-8") as f:
        catalog = [l.strip() for l in f if l.strip()]
    rank_cards = {}
    if rank_path and os.path.exists(rank_path):
        with _open_text(rank_path) as f:
            for line in f:
                try:
                    c = json.loads(line)
                    if c.get("id") and c.get("name"):
                        rank_cards[str(c["id"])] = c
                except Exception:
                    continue
    known_ids = set(details) | set(rank_cards)
    catalog = list(dict.fromkeys([cid for cid in catalog if cid in known_ids] +
                                 [cid for cid in rank_cards if cid not in details]))
    catalog_set = set(catalog)
    conn.execute("BEGIN")
    try:
        refs_rows = conn.execute(
            "SELECT d.event_id, d.recipe_id old_recipe_id, r.xcf_id, d.servings,"
            " d.added_by, d.created_at, d.sort_order FROM event_dishes d"
            " JOIN recipes r ON r.id=d.recipe_id"
            " WHERE r.source='xcf'").fetchall()
        keep_old = {r["old_recipe_id"] for r in refs_rows
                    if (not r["xcf_id"]) or (r["xcf_id"] not in known_ids)}
        refs = [r for r in refs_rows if r["old_recipe_id"] not in keep_old]
        adapted = []
        for r in conn.execute(
                "SELECT l.id local_id, o.xcf_id old_xcf FROM recipes l"
                " JOIN recipes o ON o.id=l.adapted_from WHERE l.adapted_from IS NOT NULL"):
            adapted.append((r["local_id"], r["old_xcf"]))
        if keep_old:
            ph = ",".join("?" * len(keep_old))
            args = list(keep_old)
            conn.execute(f"DELETE FROM event_dishes WHERE recipe_id IN"
                         f" (SELECT id FROM recipes WHERE source='xcf' AND id NOT IN ({ph}))", args)
            conn.execute(f"DELETE FROM recipes WHERE source='xcf' AND id NOT IN ({ph})", args)
        else:
            conn.execute("DELETE FROM event_dishes WHERE recipe_id IN"
                         " (SELECT id FROM recipes WHERE source='xcf')")
            conn.execute("DELETE FROM recipes WHERE source='xcf'")
        conn.execute("DELETE FROM search_docs WHERE source='xcf'")
        now = _now()
        n_full = n_card = 0
        for cid in catalog:
            if cid in details:
                rec = details[cid]
                cats = rec.get("categories") or []
                dish = str(cats[0]) if cats else ""
                ings = rec.get("ingredients") or []
                steps = rec.get("steps") or []
                blob = " ".join([rec.get("name", ""), dish, rec.get("author") or "",
                                 rec.get("desc") or "", " ".join(ings), " ".join(steps),
                                 " ".join(rec.get("labels") or [])]).lower()[:6000]
                heat = _count_num((rec.get("stats") or {}).get("cooked"))
                ings_j = json.dumps(ings, ensure_ascii=False)
                cur = conn.execute(
                    "INSERT INTO recipes(source,name,dish,description,author,ingredients,steps,"
                    "search_blob,created_at,xcf_id,image,detail_json,adapted_from,heat)"
                    " VALUES('xcf',?,?,?,?,?,?,?,?,?,?,?,NULL,?)",
                    (rec.get("name", ""), dish, (rec.get("desc") or "")[:2000],
                     (rec.get("author") or "")[:40], ings_j,
                     json.dumps(steps, ensure_ascii=False),
                     blob, now, cid, rec.get("cover") or "", json.dumps(rec, ensure_ascii=False),
                     heat))
                conn.execute(
                    "INSERT OR REPLACE INTO search_docs(id, source, name_l, dish_l, ings_l,"
                    " heat, rating, owner_event_id, has_detail) VALUES(?,?,?,?,?,?,?,?,?)",
                    (cur.lastrowid, "xcf", (rec.get("name") or "").lower(),
                     dish.lower(), ings_j.lower(), heat,
                     _count_num(rec.get("score")), None, 1))
                n_full += 1
            elif cid in rank_cards:
                c = rank_cards[cid]
                ings = c.get("ings") or []
                steps = []
                author = c.get("author") or ""
                desc = c.get("desc") or ""
                cover = f"/img/xcf/{cid}/cover.webp" if (
                    c.get("cover_ident") or c.get("photo280") or c.get("has_cover")) else ""
                heat = _count_num(c.get("cooked"))
                rec = {"id": cid, "name": c.get("name", ""), "desc": desc, "author": author,
                       "author_avatar": "", "cover": cover, "ingredients": ings,
                       "ingredients_detail": [], "steps": [], "step_images": [], "tips": "",
                       "score": str(c.get("score") or ""),
                       "stats": {"cooked": str(c.get("cooked") or ""),
                                 "dishes": str(c.get("dishes") or "")},
                       "difficulty": "", "duration": "", "published_at": "",
                       "categories": [], "labels": [],
                       "url": f"https://www.xiachufang.com/recipe/{cid}/",
                       "_card_only": True}
                blob = " ".join([rec["name"], author, desc, " ".join(ings)]).lower()[:6000]
                ings_j = json.dumps(ings, ensure_ascii=False)
                cur = conn.execute(
                    "INSERT INTO recipes(source,name,dish,description,author,ingredients,steps,"
                    "search_blob,created_at,xcf_id,image,detail_json,adapted_from,heat)"
                    " VALUES('xcf',?,?,?,?,?,?,?,?,?,?,?,NULL,?)",
                    (rec["name"], "", desc[:2000], author[:40], ings_j, "[]",
                     blob, now, cid, cover, json.dumps(rec, ensure_ascii=False), heat))
                conn.execute(
                    "INSERT OR REPLACE INTO search_docs(id, source, name_l, dish_l, ings_l,"
                    " heat, rating, owner_event_id, has_detail) VALUES(?,?,?,?,?,?,?,?,?)",
                    (cur.lastrowid, "xcf", rec["name"].lower(), "", ings_j.lower(),
                     heat, _count_num(c.get("score")), None, 1))
                n_card += 1
        conn.execute(
            "INSERT OR REPLACE INTO search_docs(id, source, name_l, dish_l, ings_l, heat,"
            " rating, owner_event_id, has_detail)"
            " SELECT id, source, lower(COALESCE(name,'')), lower(COALESCE(dish,'')),"
            " lower(COALESCE(ingredients,'')), COALESCE(heat,0),"
            " CASE WHEN json_valid(detail_json)"
            "   THEN COALESCE(CAST(json_extract(detail_json,'$.score') AS REAL),0) ELSE 0 END,"
            " owner_event_id, CASE WHEN detail_json IS NOT NULL AND detail_json!='' THEN 1 ELSE 0 END"
            " FROM recipes WHERE source='local' AND id NOT IN (SELECT id FROM search_docs)")
        id_map = {r["xcf_id"]: r["id"] for r in conn.execute(
            "SELECT id, xcf_id FROM recipes WHERE source='xcf' AND xcf_id IS NOT NULL")}
        for r in refs:
            nid = id_map[r["xcf_id"]]
            conn.execute(
                "INSERT INTO event_dishes(event_id,recipe_id,servings,added_by,created_at,"
                " sort_order) VALUES(?,?,?,?,?,?) ON CONFLICT(event_id,recipe_id) DO UPDATE SET"
                " servings=excluded.servings, added_by=excluded.added_by",
                (r["event_id"], nid, r["servings"], r["added_by"], r["created_at"],
                 r["sort_order"]))
        for local_id, old_xcf in adapted:
            conn.execute("UPDATE recipes SET adapted_from=? WHERE id=?",
                         (id_map.get(old_xcf), local_id))
        conn.execute("DELETE FROM app_search")
        nq = 0
        with _open_text(appsearch_path) as f:
            for line in f:
                try:
                    m = json.loads(line)
                except Exception:
                    continue
                q = (m.get("q") or "").strip()
                if not q:
                    continue
                ids = [id_map[c] for c in m.get("ids") or [] if c in id_map]
                if not ids:
                    continue
                conn.execute("INSERT OR REPLACE INTO app_search(q, ids) VALUES(?, ?)",
                             (q, json.dumps(ids)))
                nq += 1
        conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('fresh_catalog_v1','1')")
        conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('fresh_catalog_stats',?)",
                     (json.dumps({"catalog": len(catalog), "full": n_full, "card_only": n_card,
                                  "queries": nq, "event_dishes_migrated": len(refs),
                                  "ts": int(time.time())}),))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    _invalidate_cache()
    print(f"[jiayan] fresh catalog imported: dishes={len(catalog)} (full={n_full}, "
          f"card_only={n_card}) queries={nq} event_dishes_migrated={len(refs)} "
          f"kept_old={len(keep_old)} in {time.time()-t0:.2f}s", flush=True)
    return len(catalog)


def init_db():
    conn = connect()
    # WAL 只在服务启动初始化时设置一次；已是 WAL 时只读查询，避免启动瞬间和写入抢独占锁
    if str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    fresh_available = bool(
        FRESH_APPSEARCH and FRESH_CATALOG and FRESH_DETAILS and
        os.path.exists(FRESH_APPSEARCH) and os.path.exists(FRESH_CATALOG) and
        os.path.exists(FRESH_DETAILS))
    if fresh_available:
        import_fresh_catalog(conn)
    else:
        cur = conn.execute("SELECT COUNT(*) c FROM recipes WHERE source='xcf'")
        have = cur.fetchone()["c"]
        if have == 0 and os.path.exists(CORPUS_PATH):
            t0 = time.time()
            n = import_corpus(conn, CORPUS_PATH)
            conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('corpus_imported',?)", (str(n),))
            print(f"[jiayan] imported {n} xiachufang recipes in {time.time()-t0:.2f}s", flush=True)
        full_available = bool(FULL_MAP_PATH and FULL_DETAILS_PATH and
                              os.path.exists(FULL_MAP_PATH) and os.path.exists(FULL_DETAILS_PATH))
        if full_available:
            import_full_details(conn, FULL_MAP_PATH, FULL_DETAILS_PATH)
        elif os.path.exists(ENRICHED_PATH):
            t0 = time.time()
            ne = import_enriched(conn, ENRICHED_PATH)
            if ne:
                print(f"[jiayan] imported {ne} enriched xiachufang recipes (images+detail)"
                      f" in {time.time()-t0:.2f}s", flush=True)
    n_rec = conn.execute("SELECT COUNT(*) c FROM recipes").fetchone()["c"]
    n_docs = conn.execute("SELECT COUNT(*) c FROM search_docs").fetchone()["c"]
    if n_rec != n_docs:
        t0 = time.time()
        _rebuild_search_docs(conn)
        print(f"[jiayan] search_docs rebuilt: {n_rec} rows in {time.time()-t0:.2f}s", flush=True)
    conn.execute("SELECT COUNT(*) c FROM events")
    conn.commit()
    conn.close()


SAMPLE_NAMES = ["红烧肉", "番茄炒蛋", "可乐鸡翅", "清蒸鲈鱼", "糖醋排骨", "麻婆豆腐",
                "宫保鸡丁", "酸辣土豆丝", "蒜蓉西兰花", "紫菜蛋花汤", "红烧排骨", "地三鲜"]


_DETAIL_QTY_START_RE = re.compile(
    r"^(?:约|大约|大概)?\s*(?:\d|半|几|[一二两三四五六七八九十]|适量|少许|少量|若干)")
_FULLWIDTH_TRANS = str.maketrans({
    "０": "0", "１": "1", "２": "2", "３": "3", "４": "4", "５": "5", "６": "6",
    "７": "7", "８": "8", "９": "9", "．": ".", "～": "-", "〜": "-", "—": "-",
    "–": "-", "－": "-", "－": "-", "～": "-", "〜": "-",
})
_QUAL_WORDS = {
    "适量", "少许", "少量", "若干", "酌情", "酌量", "一点", "一点点", "一丢丢", "一丢", "按需",
    "随意", "看个人", "按口味", "随喜", "适中", "微量", "足量", "大量", "任意", "可选",
    "可有可无", "可加可不加", "可放可不放", "根据个人口味", "根据口味添加", "按个人口味",
    "看自己", "看情况", "自定", "自定量", "些许", "略微", "数片", "数滴", "几滴", "几个",
    "几片", "几根", "数根", "些", "少量", "少许", "按自己口味", "随自己喜好", "依据口味",
    "依个人口味", "视情况", "按人数", "按人数适量", "多点", "多一些", "多一点", "少许",
}
_QUAL_HINT_RE = re.compile(
    r"(适量|少许|少量|若干|酌情|酌量|按|根据|看|随|视|可|任|自|微|些|足|大量|适中|数片|数滴|"
    r"几滴|一点|一丢|多点|依个人|依据|喜好|口味)")
_SIZE_PREFIX_RE = re.compile(r"^(小半|大半|一半|半|十几|一(?=[小大整]))")
_AMOUNT_NAME_QTY_RE = re.compile(
    r"^(\d+(?:\.\d+)?\s*(?:克|g|G|千克|kg|KG|斤|两|个|只|根|片|勺|汤勺|汤匙|茶匙|毫升|ml|ML|"
    r"L|升|颗|粒|把|块|条|段|瓣|杯|碗|滴)[左右的约]*)(.+)$")


def _fmt_num(v: float) -> str:
    return f"{round(v, 3):g}"


def normalize_amount(amt: str) -> str:
    """把所有下厨房用量写法统一成解析器可处理的干净写法（无法定量的归「适量」）。"""
    s = str(amt or "").strip()
    if not s:
        return ""
    s = (s.replace("½", "1/2").replace("¼", "1/4").replace("¾", "3/4")
         .replace("⅓", "1/3").replace("⅔", "2/3"))
    s = s.translate(_FULLWIDTH_TRANS)
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"^各", "", s)
    s = re.sub(r"^(差不多|大约|大概|约)", "", s)
    if s in ALL_UNITS:  # 只剩单位没数字 → 分量未知
        return "适量"
    if s in _QUAL_WORDS:
        return "适量"
    # 范围分隔符统一（2一3个 / 2~3个 / 2至3个 / 2、3个）
    s = re.sub(r"(\d)\s*[~至到、或一—–-]+\s*(\d)", r"\1-\2", s)
    # 大小半 / 一半 / 半 / 十几 / 一小勺
    if s.startswith("小半") and len(s) > 2:
        s = "0.25" + s[2:]
    elif s.startswith("大半") and len(s) > 2:
        s = "0.75" + s[2:]
    elif s.startswith("一半") and len(s) > 2:
        s = "0.5" + s[2:]
    elif s.startswith("半") and len(s) > 1:
        s = "0.5" + s[1:]
    elif s.startswith("十几") and len(s) > 2:
        s = "15" + s[2:]
    else:
        m = re.match(r"^一整个(.+)$", s)
        if m:
            s = "1个" + m.group(1)
        elif _SIZE_PREFIX_RE.match(s) and s.startswith("一") and len(s) > 1:
            s = "1" + s[1:]
    # 1个半 → 1.5个
    m = re.match(r"^(\d+(?:\.\d+)?)([^\d\s.]+)半$", s)
    if m:
        try:
            s = _fmt_num(float(m.group(1)) + 0.5) + m.group(2)
        except Exception:
            pass
    # 去掉括号备注后做校验
    core = PAREN_RE.sub("", s).strip()
    if not core:
        return "适量"
    if core in _QUAL_WORDS:
        return "适量"
    p = parse_ingredient(core + "盐")
    if p and p.get("qty") is not None:
        return core
    if p and p.get("basis") == "qual":
        if _QUAL_HINT_RE.search(core) or len(core) > 6:
            return "适量"
    if re.match(r"^\d+(?:\.\d+)?$", core):  # 只有数字没单位
        return core + "份"
    return "适量"


def _is_junk_name(nm: str) -> bool:
    if not nm:
        return True
    if not re.search(r"[\u4e00-\u9fffA-Za-z]", nm):
        return True
    if re.search(r"[：:]$", nm) or re.fullmatch(r"[【\[].*[】\]]", nm):
        return True
    if re.match(r"^[👇⬇️✅❌✨🍀]+$", nm) or "👇" in nm:
        return True
    return False


def normalize_detail_ingredients(ings) -> list[dict]:
    """菜谱侧兜底：把所有下厨房「用料明细」统一清洗成 名称 / 用量 干净成对。

    覆盖：名称尾数字+纯单位用量（生抽1/勺 → 生抽/1勺）、纯单位用量（→适量）、
    序号前缀（1.花椒）、名称自带数量（60克左右的鸡蛋/1只 → 鸡蛋/1只）、
    各种口语用量（一小块/小半勺/各1个/十几粒/1个半/根据口味/👇/可选…）。
    """
    out = []
    for x in ings or []:
        if isinstance(x, dict):
            nm = str(x.get("name") or "").strip()
            amt = str(x.get("amount") or "").strip()
        else:
            nm, amt = str(x or "").strip(), ""
        if not nm:
            continue
        nm = re.sub(r"^\d+\ufe0f?\u20e3\s*", "", nm).strip()  # 1⃣️面团 → 面团
        nm = nm.strip("（）()[]【】 ")
        nm = re.sub(r"^\d+\s*[.、．)）]\s*", "", nm).strip()  # 1.花椒 → 花椒
        nm = re.sub(r"[（(].*$", "", nm).strip()  # 去掉括号备注（含未闭合括号）
        nm = re.sub(r"^(适量|少许|少量|若干)", "", nm).strip()
        if _is_junk_name(nm):
            continue
        # 名称尾部数字：生抽1+勺 / 盐4+克 / 细砂糖1+20克
        m = re.search(r"(\d+(?:\.\d+)?)$", nm)
        if m:
            base = nm[:m.start()].strip()
            if base and (re.search(r"[\u4e00-\u9fff]", base) or len(base) >= 2):
                if not amt:
                    nm = base
                    amt = m.group(1) + "份"
                elif amt in ALL_UNITS or not _DETAIL_QTY_START_RE.match(amt):
                    nm = base
                    amt = m.group(1) + amt
                else:
                    nm = base
        # 名称自带数量（仅在另有用量时剥离）
        if amt:
            m2 = _AMOUNT_NAME_QTY_RE.match(nm)
            if m2 and m2.group(2).strip():
                nm = m2.group(2).strip()
        amt2 = normalize_amount(amt)
        if _is_junk_name(nm):
            continue
        out.append({"name": nm, "amount": amt2})
    return out


def _detail_from_edited_ingredients(lines: list[str]) -> list[dict]:
    """把用户改过的食材文本行转成详情页用的「名称/用量」表。"""
    pairs = []
    for line in lines or []:
        p = parse_ingredient(line)
        if not p:
            pairs.append({"name": str(line).strip(), "amount": ""})
            continue
        name = p.get("name") or str(line).strip()
        if p.get("qty") is not None:
            amt = _fmt_num(float(p["qty"])) + (p.get("unit") or "")
        else:
            amt = "适量"
        pairs.append({"name": name, "amount": amt})
    return normalize_detail_ingredients(pairs)


def _update_recipe_detail(orig, ings: list[str], steps: list[str],
                          tips_in: bool, tips: str, si_in: bool, raw_si,
                          img_in: bool, image):
    """按字段级比较更新 detail_json 与封面图；未改动的字段原样保留。

    返回 (detail_json, image, error_msg_or_None)。
    """
    orig_ings = [str(x).strip() for x in json.loads(orig["ingredients"] or "[]")
                 if str(x).strip()]
    orig_steps = [str(x).strip() for x in json.loads(orig["steps"] or "[]")
                  if str(x).strip()]
    orig_dj = orig["detail_json"]
    d = None
    if orig_dj:
        try:
            tmp = json.loads(orig_dj)
            if isinstance(tmp, dict):
                d = tmp
        except Exception:
            d = None
    if d is None and (tips_in or si_in):
        d = {"ingredients": orig_ings, "steps": orig_steps}
    changed = False
    if d is not None:
        if ings != orig_ings:
            d["ingredients"] = ings
            d["ingredients_detail"] = _detail_from_edited_ingredients(ings)
            changed = True
        if steps != orig_steps:
            d["steps"] = steps
            if not si_in and len(steps) != len(orig_steps):
                si = d.get("step_images") or []
                d["step_images"] = [si[i] if i < len(si) else "" for i in range(len(steps))]
            if d.get("_card_only") and steps:
                d["_card_only"] = False
            changed = True
        if tips_in:
            new_tips = str(tips or "")
            if new_tips != (d.get("tips") or ""):
                d["tips"] = new_tips
                changed = True
        if si_in:
            if not isinstance(raw_si, list):
                return None, None, "步骤图格式不正确"
            cleaned = []
            for x in raw_si[:60]:
                v = _clean_img_path(x)
                if v is None:
                    return None, None, "图片地址不合法"
                cleaned.append(v)
            cleaned = (cleaned + [""] * len(steps))[:len(steps)]
            if cleaned != (d.get("step_images") or []):
                d["step_images"] = cleaned
                changed = True
        detail_json = (json.dumps(d, ensure_ascii=False)
                       if changed or not orig_dj else orig_dj)
    else:
        detail_json = orig_dj
    out_image = orig["image"] or ""
    if img_in:
        new_img = _clean_img_path(image)
        if new_img is None:
            return None, None, "图片地址不合法"
        out_image = new_img
    return detail_json, out_image, None


def detail_lines_from_ingredients(pairs: list[dict]) -> list[str]:
    """把清洗后的「名称/用量」拼成采购汇总用的文本行。"""
    lines = []
    for x in pairs or []:
        nm = (x.get("name") or "").strip()
        amt = (x.get("amount") or "").strip()
        if not nm:
            continue
        if amt and _DETAIL_QTY_START_RE.match(amt):
            lines.append((amt + nm).strip())
        else:
            lines.append(nm)
    return lines


def _detail_public(detail_json: str | None) -> dict | None:
    if not detail_json:
        return None
    try:
        d = json.loads(detail_json)
    except Exception:
        return None
    return {
        "xcf_id": d.get("id"), "source_name": d.get("name") or "", "match": d.get("_match") or "",
        "rating": d.get("score") or "",
        "stats": d.get("stats") or {}, "difficulty": d.get("difficulty") or "",
        "duration": d.get("duration") or "", "published_at": d.get("published_at") or "",
        "categories": d.get("categories") or [], "labels": d.get("labels") or [],
        "tips": d.get("tips") or "", "url": d.get("url") or "",
        "card_only": bool(d.get("_card_only")),
        "author_avatar": d.get("author_avatar") or "",
        "ingredients_detail": normalize_detail_ingredients(d.get("ingredients_detail") or []),
        "step_images": d.get("step_images") or [],
    }


def _search_meta(r: sqlite3.Row) -> dict:
    keys = r.keys()
    img = (r["image"] if "image" in keys else "") or ""
    dj = r["detail_json"] if "detail_json" in keys else None
    rating, cooked = "", ""
    if dj:
        try:
            d = json.loads(dj)
            rating = d.get("score") or ""
            cooked = (d.get("stats") or {}).get("cooked") or ""
        except Exception:
            pass
    return {"image": img, "rating": rating, "cooked": cooked, "enriched": bool(dj)}


def _row_recipe_brief(r: sqlite3.Row) -> dict:
    ings = json.loads(r["ingredients"])
    steps = json.loads(r["steps"])
    keys = r.keys()
    img = (r["image"] if "image" in keys else "") or ""
    dj = r["detail_json"] if "detail_json" in keys else None
    return {"id": r["id"], "source": r["source"], "name": r["name"], "dish": r["dish"],
            "author": r["author"], "ingredients": ings, "steps": steps,
            "description": r["description"], "image": img,
            "adapted_from": (r["adapted_from"] if "adapted_from" in keys else None),
            "detail": _detail_public(dj)}


_docs_cache = None
_docs_by_id = None
_docs_lock = threading.Lock()
_app_keys_cache = None


def _doc_tuple(r) -> tuple:
    return (r["id"], r["source"] or "", r["name_l"] or "", r["dish_l"] or "",
            r["ings_l"] or "", float(r["heat"] or 0), float(r["rating"] or 0),
            r["owner_event_id"], 1 if r["has_detail"] else 0)


def _rebuild_search_docs(conn: sqlite3.Connection):
    """重建搜索轻量索引表（不含 detail_json / search_blob，约 10MB）。"""
    conn.execute("DELETE FROM search_docs")
    conn.execute(
        "INSERT INTO search_docs(id, source, name_l, dish_l, ings_l, heat, rating,"
        " owner_event_id, has_detail)"
        " SELECT id, source, lower(COALESCE(name,'')), lower(COALESCE(dish,'')),"
        " lower(COALESCE(ingredients,'')), COALESCE(heat,0),"
        " CASE WHEN json_valid(detail_json)"
        "   THEN COALESCE(CAST(json_extract(detail_json,'$.score') AS REAL),0) ELSE 0 END,"
        " owner_event_id, CASE WHEN detail_json IS NOT NULL AND detail_json!='' THEN 1 ELSE 0 END"
        " FROM recipes")


def _ensure_docs(conn: sqlite3.Connection):
    global _docs_cache, _docs_by_id
    if _docs_cache is None:
        with _docs_lock:
            if _docs_cache is None:
                rows = conn.execute(
                    "SELECT id, source, name_l, dish_l, ings_l, heat, rating,"
                    " owner_event_id, has_detail FROM search_docs").fetchall()
                docs = [_doc_tuple(r) for r in rows]
                _docs_by_id = {d[0]: d for d in docs}
                _docs_cache = docs
    return _docs_cache, _docs_by_id


def _warm_docs():
    try:
        conn = connect()
        _ensure_docs(conn)
        conn.close()
    except Exception as e:
        print(f"[jiayan] warm search_docs failed: {e}", flush=True)


def _upsert_search_doc(conn: sqlite3.Connection, rid: int):
    row = conn.execute(
        "SELECT id, source, lower(COALESCE(name,'')) name_l, lower(COALESCE(dish,'')) dish_l,"
        " lower(COALESCE(ingredients,'')) ings_l, COALESCE(heat,0) heat,"
        " CASE WHEN json_valid(detail_json)"
        "   THEN COALESCE(CAST(json_extract(detail_json,'$.score') AS REAL),0) ELSE 0 END rating,"
        " owner_event_id,"
        " CASE WHEN detail_json IS NOT NULL AND detail_json!='' THEN 1 ELSE 0 END has_detail"
        " FROM recipes WHERE id=?", (rid,)).fetchone()
    if row is None:
        return
    conn.execute(
        "INSERT OR REPLACE INTO search_docs(id, source, name_l, dish_l, ings_l, heat,"
        " rating, owner_event_id, has_detail) VALUES(?,?,?,?,?,?,?,?,?)", tuple(row))
    doc = _doc_tuple(row)
    with _docs_lock:
        if _docs_cache is not None:
            old = _docs_by_id.get(rid) if _docs_by_id is not None else None
            if old is None:
                _docs_cache.append(doc)
            else:
                try:
                    _docs_cache[_docs_cache.index(old)] = doc
                except ValueError:
                    _docs_cache.append(doc)
            if _docs_by_id is not None:
                _docs_by_id[rid] = doc


def _invalidate_cache():
    global _docs_cache, _docs_by_id, _app_keys_cache
    with _docs_lock:
        _docs_cache = None
        _docs_by_id = None
    _app_keys_cache = None


_QUERY_SUFFIX_RE = re.compile(r"(的做法|怎么做|做法|菜谱|教程|大全|家常做法)$")


def _query_variants(q: str) -> list[str]:
    raw = (q or "").strip()
    out = []

    def add(x):
        x = (x or "").strip()
        if x and x not in out:
            out.append(x)

    add(raw)
    add(re.sub(r"\s+", "", raw))
    for base in list(out):
        add(_QUERY_SUFFIX_RE.sub("", base))
    return out[:6]


def _bigrams(s: str) -> list[str]:
    return [s[i:i + 2] for i in range(len(s) - 1)] if len(s) >= 2 else []


def _norm_q(s: str) -> str:
    return re.sub(r"\s+", "", (s or "")).lower()


def _is_subseq(shorter: str, longer: str) -> bool:
    it = iter(longer)
    return all(ch in it for ch in shorter)


def _app_keys(conn):
    """把 app_search 全部查询词载入内存（约 2.2k 条），支持精确 + 近似匹配。"""
    global _app_keys_cache
    if _app_keys_cache is None:
        exact, norm_exact, items = {}, {}, []
        for r in conn.execute("SELECT q, ids FROM app_search").fetchall():
            try:
                ids = json.loads(r["ids"])
            except Exception:
                continue
            if not ids:
                continue
            q0 = r["q"]
            nk = _norm_q(q0)
            exact[q0] = ids
            norm_exact[nk] = ids
            items.append((nk, ids))
        _app_keys_cache = {"exact": exact, "norm": norm_exact, "items": items}
    return _app_keys_cache


def _app_search_ids(conn, q: str):
    cache = _app_keys(conn)
    variants = _query_variants(q)
    for v in variants:
        if v in cache["exact"]:
            return cache["exact"][v]
    for v in variants:
        nv = _norm_q(v)
        if nv in cache["norm"]:
            return cache["norm"][nv]
    # 近似：查询词与已抓查询词只差 1–2 个字（如「西红柿炒蛋」≈「西红柿炒鸡蛋」）
    for v in variants:
        nv = _norm_q(v)
        if len(nv) < 3:
            continue
        best = None
        for nk, ids in cache["items"]:
            gap = None
            if len(nv) <= len(nk) and _is_subseq(nv, nk):
                gap = len(nk) - len(nv)
            elif len(nk) >= 4 and len(nk) <= len(nv) and _is_subseq(nk, nv):
                # 用户多打了一两个字（如「家常可乐鸡翅」）：只认 4 字以上的已知词，避免「土豆牛肋条」被短词「土豆条」抢走
                gap = len(nv) - len(nk)
            if gap is not None and gap <= 2:
                cand = (gap, -len(nk))
                if best is None or cand < best[0]:
                    best = (cand, ids)
        if best is not None:
            return best[1]
    return None


def _hydrate_results(conn, ids: list, limit: int) -> list[dict]:
    ids = ids[:limit]
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT * FROM recipes WHERE id IN ({ph})", ids).fetchall()
    by_id = {r["id"]: r for r in rows}
    out = []
    for rank, rid in enumerate(ids):
        r = by_id.get(rid)
        if r is None:
            continue
        b = _row_recipe_brief(r)
        out.append({
            "id": r["id"], "source": r["source"], "name": r["name"],
            "dish": r["dish"] or "", "author": r["author"] or "",
            "ingredients_preview": b["ingredients"][:5], "steps_count": len(b["steps"]),
            "score": round(max(1.0, 100 - rank * 2), 1), "app_rank": rank + 1,
            **_search_meta(r),
        })
    return out


def search_recipes(conn: sqlite3.Connection, q: str, limit: int = 20,
                   allowed_events=None) -> list[dict]:
    q = (q or "").strip()[:40]
    limit = max(1, min(limit, MAX_LIMIT))
    allowed = set(allowed_events or [])
    if not q:
        out, seen = [], set()
        for nm in SAMPLE_NAMES:
            ids = _app_search_ids(conn, nm) or []
            if not ids:
                r = conn.execute(
                    "SELECT * FROM recipes WHERE source='xcf' AND name=?"
                    " ORDER BY (detail_json IS NOT NULL) DESC, id ASC LIMIT 1",
                    (nm,)).fetchone()
                if r:
                    ids = [r["id"]]
            for rid in ids[:1]:
                if rid not in seen:
                    seen.add(rid)
                    out.extend(_hydrate_results(conn, [rid], 1))
            if len(out) >= 12:
                break
        if len(out) < 12:
            for r in conn.execute(
                    "SELECT id FROM recipes WHERE detail_json IS NOT NULL"
                    " ORDER BY (source='local') DESC, id DESC LIMIT 30").fetchall():
                if r["id"] not in seen:
                    seen.add(r["id"])
                    out.extend(_hydrate_results(conn, [r["id"]], 1))
                if len(out) >= 12:
                    break
        return out[:12]

    # 1) 下厨房 App 搜索快照（一次性抓取、离线保存；运行期不联网）
    ids = _app_search_ids(conn, q)
    if ids:
        res = _hydrate_results(conn, ids, limit)
        if res:
            return res
    # 2) 本地全文兜底（离线目录 + 本人家宴的家人投稿）
    return _search_local_fallback(conn, q, limit, allowed)


def _local_scored(conn: sqlite3.Connection, q: str, allowed_events=None):
    """本地轻量索引打分（App 搜索快照之外的补充/兜底）：返回 [(score, doc_tuple)]。"""
    q = (q or "").strip()[:40]
    if not q:
        return []
    allowed = set(allowed_events or [])
    tokens = [t.lower() for t in q.split() if t.strip()][:5]
    qlow = q.lower()
    qlow_ns = re.sub(r"\s+", "", qlow)
    token_info = [(t, _bigrams(t)) for t in tokens]
    docs, _ = _ensure_docs(conn)
    scored = []
    for d in docs:
        rid, src, name, dish, ings_l, heat, _rating_v, owner_ev, has_detail = d
        if src == "local":
            continue  # 家宴内改编/投稿的食谱只在当前家宴菜单使用，不进全局食谱库
        score = 0.0
        ok = True
        any_hit = False
        for t, bgs in token_info:
            if t in name or t in dish or t in ings_l:
                any_hit = True
                if t in name:
                    score += 60
                if name == qlow or name == qlow_ns:
                    score += 40
                if name.startswith(qlow_ns):
                    score += 12
                if t in dish:
                    score += 25
                score += 4
            else:
                # 容错：按菜名/菜系的二字片段匹配（「土豆牛肋条」≈「土豆炖牛肋条」），
                # 只认 ≥65% 片段命中，避免「小青龙」因半个词匹配到一堆无关热门菜
                if not bgs:
                    ok = False
                    break
                nhit = sum(1 for bg in bgs if bg in name)
                dhit = sum(1 for bg in bgs if bg in dish)
                nratio = nhit / len(bgs)
                dratio = dhit / len(bgs)
                best = max(nratio, dratio)
                if best < 0.65 or (len(t) >= 4 and max(nhit, dhit) < 2):
                    ok = False
                    break
                any_hit = True
                score += nratio * 50 + dratio * 15 + best * 8
                if nratio >= 0.75:
                    score += 10
        if not ok or not any_hit:
            continue
        if src == "local":
            score += 6
        if has_detail:
            score += 30  # 有图文详情的优先
        if heat:
            score += min(12.0, math.log10(float(heat) + 1) * 3)  # 同分时热门靠前
        score -= min(len(name), 30) * 0.2
        scored.append((score, d))
    scored.sort(key=lambda x: (-x[0], len(x[1][2]), x[1][0]))
    return scored


def _hydrate_ordered(conn, ordered):
    """ordered: [(recipe_id, score, app_rank, rank)] → 补齐当前页卡片字段。"""
    if not ordered:
        return []
    ids = [x[0] for x in ordered]
    ph = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT * FROM recipes WHERE id IN ({ph})", ids).fetchall()
    by_id = {r["id"]: r for r in rows}
    out = []
    for rid, score, app_rank, rank in ordered:
        r = by_id.get(rid)
        if r is None:
            continue
        b = _row_recipe_brief(r)
        item = {"id": rid, "source": r["source"], "name": r["name"],
                "dish": r["dish"] or "", "author": r["author"] or "",
                "ingredients_preview": b["ingredients"][:5],
                "steps_count": len(b["steps"]),
                "score": round(score, 1), **_search_meta(r)}
        if rank is not None:
            item["rank"] = rank
        if app_rank is not None:
            item["app_rank"] = app_rank
        out.append(item)
    return out


def _search_local_fallback(conn: sqlite3.Connection, q: str, limit: int = 20,
                           allowed_events=None) -> list[dict]:
    q = (q or "").strip()[:40]
    limit = max(1, min(limit, MAX_LIMIT))
    allowed = set(allowed_events or [])
    if not q:
        out, seen = [], set()
        for nm in SAMPLE_NAMES:
            r = conn.execute(
                "SELECT * FROM recipes WHERE source='xcf' AND name=?"
                " ORDER BY (detail_json IS NOT NULL) DESC, id ASC LIMIT 1",
                (nm,)).fetchone()
            if r and r["id"] not in seen:
                seen.add(r["id"])
                out.append(r)
        if len(out) < 12:
            for r in conn.execute(
                    "SELECT * FROM recipes WHERE source='xcf' AND detail_json IS NOT NULL"
                    " ORDER BY id ASC LIMIT 60").fetchall():
                if r["id"] not in seen:
                    seen.add(r["id"])
                    out.append(r)
                if len(out) >= 12:
                    break
        items = []
        for r in out[:12]:
            b = _row_recipe_brief(r)
            items.append({"id": b["id"], "source": b["source"], "name": b["name"],
                          "dish": b["dish"], "author": b["author"],
                          "ingredients_preview": b["ingredients"][:5],
                          "steps_count": len(b["steps"]),
                          **_search_meta(r)})
        return items
    scored = _local_scored(conn, q, allowed)[:limit]
    ordered = [(d[0], sc, None, i + 1) for i, (sc, d) in enumerate(scored)]
    return _hydrate_ordered(conn, ordered)


def search_recipes_page(conn: sqlite3.Connection, q: str, page: int = 1, page_size: int = 20,
                        allowed_events=None) -> dict:
    """按排名返回全量结果并分页：App 搜索快照排名在前，其后是本地全文匹配（去重）。"""
    q = (q or "").strip()[:40]
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 60))
    allowed = set(allowed_events or [])
    if not q:
        # 没搜索词：直接分页浏览全量下厨房离线目录（按目录排名顺序）
        total = conn.execute(
            "SELECT COUNT(*) c FROM recipes WHERE source='xcf'").fetchone()["c"]
        start = (page - 1) * page_size
        db_rows = conn.execute(
            "SELECT id FROM recipes WHERE source='xcf' ORDER BY heat DESC, id ASC"
            " LIMIT ? OFFSET ?", (page_size, start)).fetchall()
        ordered = [(r["id"], max(1.0, 100.0 - i * 0.01), None, start + i + 1)
                   for i, r in enumerate(db_rows)]
        results = _hydrate_ordered(conn, ordered)
        return {"total": total, "page": page, "page_size": page_size,
                "has_more": start + len(db_rows) < total, "results": results}
    docs, by_doc = _ensure_docs(conn)
    app_ids = [rid for rid in (_app_search_ids(conn, q) or []) if rid in by_doc]
    app_rank = {rid: i + 1 for i, rid in enumerate(app_ids)}
    app_set = set(app_ids)
    local = [(d, sc) for sc, d in _local_scored(conn, q, allowed) if d[0] not in app_set]
    merged = [(by_doc[rid], 0.0) for rid in app_ids] + local
    # 统一按「做过人数」降序（同分按评分、id），App 原序只保留 app_rank 供参考
    def _heat_key(item):
        d = item[0]
        return (-d[5], -d[6], d[0])
    merged.sort(key=_heat_key)
    total = len(merged)
    start = (page - 1) * page_size
    sl = [(d[0], sc, app_rank.get(d[0]), start + i + 1)
          for i, (d, sc) in enumerate(merged[start:start + page_size])]
    results = _hydrate_ordered(conn, sl)
    return {"total": total, "page": page, "page_size": page_size,
            "has_more": start + len(sl) < total, "results": results}


def _rating(dj):
    if not dj:
        return ""
    try:
        return json.loads(dj).get("score") or ""
    except Exception:
        return ""


def _cooked(dj):
    if not dj:
        return ""
    try:
        return (json.loads(dj).get("stats") or {}).get("cooked") or ""
    except Exception:
        return ""


_ensure_lock = threading.Lock()


def ensure_db():
    global _initialized
    with _ensure_lock:
        if not _initialized:
            init_db()
            _initialized = True


_initialized = False


# ---------------------------------------------------------------------------
# 业务操作
# ---------------------------------------------------------------------------
def get_event_or_404(conn, event_id: int):
    ev = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    return ev


# ---------------------------------------------------------------------------
# 账号（昵称 + 密码，简化版登录/注册）
# ---------------------------------------------------------------------------
PBKDF2_ITERATIONS = 120000
PW_MIN_LEN = 4
PW_MAX_LEN = 64


def _nick_key(nickname: str) -> str:
    return str(nickname or "").strip().casefold()


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                             bytes.fromhex(salt), PBKDF2_ITERATIONS)
    return salt, dk.hex()


def verify_password(password: str, salt: str, pwd_hash: str) -> bool:
    _, got = hash_password(password, salt)
    return hmac.compare_digest(got, pwd_hash)


def get_account(conn, uid: str | None):
    if not uid:
        return None
    return conn.execute("SELECT * FROM accounts WHERE uid=?", (uid,)).fetchone()


def find_account_by_nick(conn, nickname: str):
    key = _nick_key(nickname)
    if not key:
        return None
    return conn.execute("SELECT * FROM accounts WHERE nickname_key=?", (key,)).fetchone()


def find_legacy_uid(conn, nickname: str, prefer_uid: str | None = None):
    """旧数据（访客/成员）里同昵称但还没设密码的账号 → 选一个最可能的本尊 uid。

    评分：创建人 20 / 成员 5 / 投稿 3 / 访客记录 1；当前浏览器 uid 同昵称 +2
    （但不会压过创建人，避免同昵称双 uid 时丢失 owner 权限）。
    """
    key = _nick_key(nickname)
    if not key:
        return None
    cands: dict[str, dict] = {}
    for r in conn.execute(
            "SELECT uid, nickname FROM visitors WHERE trim(nickname)!=''").fetchall():
        if _nick_key(r["nickname"]) == key:
            c = cands.setdefault(r["uid"], {"uid": r["uid"], "nickname": r["nickname"],
                                            "score": 0})
            c["score"] += 1
    for r in conn.execute(
            "SELECT uid, nickname, role FROM event_members WHERE trim(nickname)!=''").fetchall():
        if _nick_key(r["nickname"]) == key:
            c = cands.setdefault(r["uid"], {"uid": r["uid"], "nickname": r["nickname"],
                                            "score": 0})
            c["score"] += 20 if r["role"] == "owner" else 5
    for r in conn.execute(
            "SELECT owner_uid, author FROM recipes WHERE owner_uid IS NOT NULL"
            " AND owner_uid!='' AND trim(author)!=''").fetchall():
        if _nick_key(r["author"]) == key:
            c = cands.setdefault(r["owner_uid"], {"uid": r["owner_uid"],
                                                  "nickname": r["author"], "score": 0})
            c["score"] += 3
    for r in conn.execute(
            "SELECT owner_uid FROM events WHERE owner_uid IS NOT NULL AND owner_uid!=''").fetchall():
        if r["owner_uid"] in cands:
            cands[r["owner_uid"]]["score"] += 20
    if prefer_uid and prefer_uid in cands:
        cands[prefer_uid]["score"] += 2
    if not cands:
        return None
    # 同分优先 prefer_uid，再按 uid 字典序稳定
    best = max(cands.values(),
               key=lambda c: (c["score"], 1 if c["uid"] == prefer_uid else 0, c["uid"]))
    return best


def account_public(acc) -> dict:
    if not acc:
        return {}
    return {"uid": acc["uid"], "nickname": acc["nickname"],
            "created_at": acc["created_at"], "last_login_at": acc["last_login_at"] or ""}


def list_dishes(conn, event_id: int, viewer_uid: str | None = None) -> list[dict]:
    rows = conn.execute(
        "SELECT d.id dish_id, d.servings, d.added_by, d.created_at, d.sort_order,"
        " r.id recipe_id, r.source,"
        " r.name, r.dish, r.author, r.ingredients, r.steps, r.owner_uid"
        " FROM event_dishes d JOIN recipes r ON r.id=d.recipe_id"
        " WHERE d.event_id=?"
        " ORDER BY CASE WHEN d.sort_order IS NULL THEN d.id ELSE d.sort_order END ASC,"
        " d.id ASC", (event_id,)).fetchall()
    out = []
    for r in rows:
        if viewer_uid and r["source"] == "xcf":
            edit_mode = "adapt"  # 直接加入的下厨房菜：可另存为家宴自家版本，不改主页原谱
        elif (viewer_uid and r["source"] == "local" and r["owner_uid"]
              and r["owner_uid"] == viewer_uid):
            edit_mode = "update"
        else:
            edit_mode = ""
        out.append({"dish_id": r["dish_id"], "recipe_id": r["recipe_id"],
                    "source": r["source"], "name": r["name"], "dish": r["dish"],
                    "author": r["author"], "servings": r["servings"],
                    "added_by": r["added_by"], "created_at": r["created_at"],
                    "sort_order": r["sort_order"],
                    "can_edit": bool(edit_mode), "edit_mode": edit_mode,
                    "ingredients": json.loads(r["ingredients"]),
                    "steps": json.loads(r["steps"])})
    return out


def get_member(conn, event_id: int, uid: str):
    if not uid:
        return None
    return conn.execute("SELECT * FROM event_members WHERE event_id=? AND uid=?",
                        (event_id, uid)).fetchone()


def my_events(conn, uid: str):
    if not uid:
        return []
    return conn.execute(
        "SELECT e.id, e.name, e.date, e.created_at, m.nickname, m.role"
        " FROM event_members m JOIN events e ON e.id=m.event_id"
        " WHERE m.uid=? ORDER BY e.id DESC", (uid,)).fetchall()


def my_event_ids(conn, uid: str) -> list[int]:
    if not uid:
        return []
    return [r["event_id"] for r in conn.execute(
        "SELECT event_id FROM event_members WHERE uid=?", (uid,)).fetchall()]


def event_payload(conn, event_id: int, uid: str) -> dict:
    ev = get_event_or_404(conn, event_id)
    member = get_member(conn, event_id, uid)
    dishes = list_dishes(conn, event_id, uid)
    events = [{"id": r["id"], "name": r["name"], "date": r["date"], "role": r["role"]}
              for r in my_events(conn, uid)]
    ev_public = {"id": ev["id"], "name": ev["name"], "date": ev["date"],
                 "created_at": ev["created_at"]}
    if member:
        ev_public.update({"role": member["role"], "nickname": member["nickname"],
                          "invite_token": ev["invite_token"] if member["role"] == "owner" else "",
                          "member_count": conn.execute(
                              "SELECT COUNT(*) c FROM event_members WHERE event_id=?",
                              (event_id,)).fetchone()["c"]})
    return {"event": ev_public, "events": events, "dishes": dishes,
            "me": {"uid": uid, "nickname": member["nickname"] if member else ""}}


def aggregate_event(conn, event_id: int, with_checks: bool = False) -> dict:
    dishes = list_dishes(conn, event_id)
    agg = aggregate_dishes(dishes)
    if with_checks:
        checks = {}
        for r in conn.execute("SELECT item_key, checked FROM shopping_checks WHERE event_id=?",
                              (event_id,)):
            k = r["item_key"]
            v = bool(r["checked"])
            checks[k] = v
            # 旧版 key 形如「生抽|u:勺」「盐|qual」，迁移到按食材名的新 key
            if "|" in k:
                checks.setdefault(k.split("|", 1)[0], v)
        for it in agg["items"]:
            it["checked"] = checks.get(it["key"], False)
        agg["stats"]["checked"] = sum(1 for it in agg["items"] if it["checked"])
    return agg


def export_shopping_text(conn, event_id: int) -> tuple[str, dict]:
    ev = get_event_or_404(conn, event_id)
    agg = aggregate_event(conn, event_id, with_checks=True)
    lines = [f"家宴采购清单 · {ev['name']}（{ev['date'] or '未定日期'}）",
             f"已买 {agg['stats']['checked']}/{agg['stats']['items']} 项 · "
             f"{agg['stats']['dishes']} 道菜", ""]
    cur_cat = None
    for it in agg["items"]:
        if it["category"] != cur_cat:
            cur_cat = it["category"]
            lines.append(f"【{cur_cat}】")
        mark = "☑" if it["checked"] else "☐"
        src = " + ".join(f"{b['dish']} {b['contribution']}" for b in it["breakdown"])
        lines.append(f"{mark} {it['name']} {it['qty_text']}  ← {src}")
    return "\n".join(lines) + "\n", agg


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def _int(s):
    try:
        return int(s)
    except Exception:
        return None


class Handler(BaseHTTPRequestHandler):
    server_version = "Jiayan/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write("[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), fmt % args))
        sys.stdout.flush()

    # -- helpers
    def _uid(self, create: bool = False) -> str | None:
        """访客标识：HttpOnly Cookie jy_uid（32 位 hex）。"""
        if getattr(self, "_uid_val", None):
            return self._uid_val
        raw = self.headers.get("Cookie") or ""
        m = re.search(r"(?:^|;\s*)jy_uid=([a-f0-9]{32})(?:;|$)", raw)
        if m:
            self._uid_val = m.group(1)
            return self._uid_val
        if create:
            self._uid_val = secrets.token_hex(16)
            self._cookie_uid = self._uid_val
            return self._uid_val
        return None

    def _require_member(self, conn, eid: int):
        uid = self._uid(False)
        if not uid:
            return None, None
        return get_member(conn, eid, uid), uid

    def _client_ip(self) -> str:
        xff = self.headers.get("X-Forwarded-For") or ""
        if xff:
            return xff.split(",")[0].strip()[:64]
        return (self.client_address[0] if self.client_address else "")[:64]

    def _touch_visitor(self, conn, uid: str, nickname: str = ""):
        if not uid:
            return
        now = _now()
        conn.execute(
            "INSERT INTO visitors(uid,first_seen,last_seen,last_ip,last_ua,nickname)"
            " VALUES(?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET"
            " last_seen=excluded.last_seen, last_ip=excluded.last_ip,"
            " last_ua=excluded.last_ua,"
            " nickname=CASE WHEN excluded.nickname!='' THEN excluded.nickname"
            " ELSE visitors.nickname END",
            (uid, now, now, self._client_ip(),
             (self.headers.get("User-Agent") or "")[:200], nickname or ""))

    def _audit(self, conn, uid: str, action: str, event_id=None, detail: str = "",
               nickname: str = ""):
        now = _now()
        if uid:
            self._touch_visitor(conn, uid, nickname)
        conn.execute(
            "INSERT INTO audit_log(ts,uid,nickname,action,event_id,detail,ip)"
            " VALUES(?,?,?,?,?,?,?)",
            (now, uid or "", nickname or "", action, event_id, (detail or "")[:500],
             self._client_ip()))

    def _admin_token(self) -> str | None:
        raw = self.headers.get("Cookie") or ""
        m = re.search(r"(?:^|;\s*)jy_admin=([A-Za-z0-9_-]{16,64})(?:;|$)", raw)
        return m.group(1) if m else None

    def _require_admin(self, conn):
        tok = self._admin_token()
        if not tok:
            return None
        row = conn.execute("SELECT * FROM admin_sessions WHERE token=?", (tok,)).fetchone()
        if not row or row["expires_at"] < _now():
            return None
        return row

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        # 任何 POST/DELETE 响应前都要把请求体读干净，否则 HTTP/1.1 keep-alive
        # 复用连接时下一请求开头会带上残留的 "{}"，被解析成 "{}GET" → 501。
        if (getattr(self, "_body_raw", None) is None and
                self.command in ("POST", "PUT", "PATCH", "DELETE")):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except Exception:
                n = 0
            if 0 < n <= MAX_BODY:
                try:
                    self.rfile.read(n)
                except Exception:
                    pass
            self._body_raw = b""
        hdrs = {
            "Content-Type": ctype,
            "Content-Length": str(len(body)),
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "Cache-Control": "no-store",
        }
        hdrs.update(extra or {})
        cookies = []
        ck = getattr(self, "_cookie_uid", None)
        if ck == "":
            cookies.append("jy_uid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
        elif ck:
            cookies.append(f"jy_uid={ck}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax")
        ck2 = getattr(self, "_cookie_admin", None)
        if ck2 == "":
            cookies.append("jy_admin=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
        elif ck2:
            cookies.append(f"jy_admin={ck2}; Path=/; Max-Age=604800; HttpOnly; SameSite=Lax")
        self.send_response(status)
        for k, v in hdrs.items():
            self.send_header(k, v)
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _serve_img(self, rel: str):
        if not rel or ".." in rel or rel.startswith("/") or "\x00" in rel:
            return self._err(404, "图片不存在")
        base = os.path.realpath(STATIC_IMG_DIR)
        fp = os.path.realpath(os.path.join(base, rel))
        if not (fp == base or fp.startswith(base + os.sep)) or not os.path.isfile(fp):
            return self._err(404, "图片不存在")
        ext = os.path.splitext(fp)[1].lower()
        ctype = {".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".png": "image/png", ".gif": "image/gif"}.get(ext, "application/octet-stream")
        with open(fp, "rb") as f:
            data = f.read()
        return self._send(200, data, ctype, {
            "Cache-Control": "public, max-age=604800, immutable"})

    def _json(self, status: int, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _err(self, status: int, msg: str):
        self._json(status, {"error": msg})

    def _body_json(self, max_bytes: int = MAX_BODY):
        if getattr(self, "_body_raw", None) is not None:
            raw = self._body_raw
            self._body_raw = raw
        else:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except Exception:
                n = 0
            if n <= 0:
                self._body_raw = b""
                return {}
            if n > max_bytes:
                self.close_connection = True
                raise ValueError("请求体过大")
            raw = self.rfile.read(n)
            self._body_raw = raw
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("JSON 不合法")
        if not isinstance(data, dict):
            raise ValueError("JSON 必须是对象")
        return data

    def _clean_str(self, v, maxlen: int, default: str = "") -> str:
        if v is None:
            return default
        s = str(v).strip()
        return s[:maxlen]

    def _clean_list(self, v, max_items: int, max_len: int) -> list[str]:
        if not isinstance(v, list):
            return []
        out = []
        for x in v[:max_items]:
            s = str(x).strip()[:max_len]
            if s:
                out.append(s)
        return out

    # -- routing
    def do_GET(self):
        self._route("GET")

    def do_HEAD(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_DELETE(self):
        self._route("DELETE")

    def _route(self, method: str):
        try:
            # 每个请求重新解析访客 cookie：Caddy 到上游是 keep-alive，Handler 实例会复用，
            # 绝不能把上一个请求的 uid 缓存留在 self 上（会串号/泄露）。
            self._uid_val = None
            self._cookie_uid = None
            self._cookie_admin = None
            self._body_raw = None
            ensure_db()
            u = urlparse(self.path)
            path = unquote(u.path)
            qs = parse_qs(u.query)
            if method == "GET" and path in ("/", "/index.html"):
                with open(STATIC_INDEX, "rb") as f:
                    html = f.read()
                return self._send(200, html, "text/html; charset=utf-8", {
                    "Content-Security-Policy":
                        "default-src 'self'; img-src 'self' data:; "
                        "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                        "base-uri 'none'; frame-ancestors 'self'",
                })
            if method == "GET" and path in ("/admin", "/admin/"):
                with open(STATIC_ADMIN, "rb") as f:
                    html = f.read()
                return self._send(200, html, "text/html; charset=utf-8", {
                    "Content-Security-Policy":
                        "default-src 'self'; img-src 'self' data:; "
                        "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                        "base-uri 'none'; frame-ancestors 'self'",
                })
            if method == "GET" and path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if method == "GET" and path.startswith("/img/"):
                return self._serve_img(path[len("/img/"):])
            if method == "GET" and path == "/healthz":
                conn = connect()
                n = conn.execute("SELECT COUNT(*) c FROM recipes").fetchone()["c"]
                nx = conn.execute("SELECT COUNT(*) c FROM recipes WHERE source='xcf'").fetchone()["c"]
                ne = conn.execute(
                    "SELECT COUNT(*) c FROM recipes WHERE detail_json IS NOT NULL").fetchone()["c"]
                nq = conn.execute("SELECT COUNT(*) c FROM app_search").fetchone()["c"]
                conn.close()
                return self._json(200, {"ok": True, "version": VERSION, "recipes": n,
                                        "xcf_recipes": nx, "enriched_recipes": ne,
                                        "app_search_queries": nq})
            if method == "GET" and path == "/api/state":
                conn = connect()
                uid = self._uid(True)
                eid = _int((qs.get("event_id") or [None])[0])
                if eid is not None and not get_member(conn, eid, uid):
                    eid = None
                if eid is None:
                    mine = my_events(conn, uid)
                    eid = mine[0]["id"] if mine else None
                if eid is None:
                    payload = {"event": None, "events": [], "dishes": [],
                               "me": {"uid": uid, "nickname": ""}}
                else:
                    payload = event_payload(conn, eid, uid)
                acc = get_account(conn, uid)
                me = payload.setdefault("me", {})
                me["logged_in"] = bool(acc)
                if acc:
                    me["account_nickname"] = acc["nickname"]
                    if not me.get("nickname"):
                        me["nickname"] = acc["nickname"]
                payload["auth"] = {"logged_in": bool(acc),
                                   "nickname": acc["nickname"] if acc else ""}
                payload["version"] = VERSION
                payload["corpus_count"] = conn.execute(
                    "SELECT COUNT(*) c FROM recipes WHERE source='xcf'").fetchone()["c"]
                self._touch_visitor(conn, uid, payload.get("me", {}).get("nickname", ""))
                conn.commit()
                conn.close()
                return self._json(200, payload)

            # ---- 简化版账号：昵称 + 密码 ----
            if method == "GET" and path == "/api/auth/check":
                nickname = self._clean_str((qs.get("nickname") or [""])[0], 16)
                if not _nick_key(nickname):
                    return self._json(200, {"nickname": "", "exists": False,
                                            "can_login": False, "needs_setup": False})
                conn = connect()
                acc = find_account_by_nick(conn, nickname)
                if acc:
                    out = {"nickname": acc["nickname"], "exists": True,
                           "can_login": True, "needs_setup": False}
                else:
                    legacy = find_legacy_uid(conn, nickname)
                    out = {"nickname": nickname, "exists": bool(legacy),
                           "can_login": False, "needs_setup": bool(legacy)}
                conn.close()
                return self._json(200, out)

            if method == "POST" and path == "/api/auth/login":
                data = self._body_json()
                nickname = self._clean_str(data.get("nickname"), 16)
                password = str(data.get("password") or "")
                if not _nick_key(nickname):
                    return self._err(400, "请输入昵称")
                if not password:
                    return self._err(400, "请输入密码")
                conn = connect()
                acc = find_account_by_nick(conn, nickname)
                if not acc:
                    conn.close()
                    return self._json(404, {"error": "该昵称还没有注册，请设置密码完成注册",
                                            "code": "not_found"})
                if not verify_password(password, acc["salt"], acc["pwd_hash"]):
                    conn.close()
                    return self._json(401, {"error": "密码错误", "code": "bad_password"})
                uid = acc["uid"]
                now = _now()
                conn.execute("UPDATE accounts SET last_login_at=?, updated_at=? WHERE uid=?",
                             (now, now, uid))
                self._uid_val = uid
                self._cookie_uid = uid
                self._touch_visitor(conn, uid, acc["nickname"])
                self._audit(conn, uid, "account_login", detail="密码登录", nickname=acc["nickname"])
                conn.commit()
                conn.close()
                return self._json(200, {"ok": True, "uid": uid, "nickname": acc["nickname"],
                                        "logged_in": True, "created": False})

            if method == "POST" and path == "/api/auth/register":
                data = self._body_json()
                nickname = self._clean_str(data.get("nickname"), 16)
                password = str(data.get("password") or "")
                confirm = data.get("confirm")
                if not _nick_key(nickname):
                    return self._err(400, "请输入昵称")
                if len(password) < PW_MIN_LEN or len(password) > PW_MAX_LEN:
                    return self._err(400, f"密码长度需为 {PW_MIN_LEN}–{PW_MAX_LEN} 位")
                if confirm is not None and str(confirm) != password:
                    return self._err(400, "两次输入的密码不一致")
                conn = connect()
                cur_uid = self._uid(False)
                if find_account_by_nick(conn, nickname):
                    conn.close()
                    return self._json(409, {"error": "该昵称已注册，请直接登录",
                                            "code": "exists"})
                legacy = find_legacy_uid(conn, nickname, prefer_uid=cur_uid)
                if legacy:
                    uid = legacy["uid"]
                    display = legacy["nickname"].strip()
                else:
                    display = nickname
                    if cur_uid and not get_account(conn, cur_uid):
                        uid = cur_uid
                    else:
                        uid = secrets.token_hex(16)
                salt, pwd_hash = hash_password(password)
                now = _now()
                try:
                    conn.execute(
                        "INSERT INTO accounts(uid,nickname,nickname_key,salt,pwd_hash,"
                        "created_at,updated_at,last_login_at) VALUES(?,?,?,?,?,?,?,?)",
                        (uid, display, _nick_key(display), salt, pwd_hash, now, now, now))
                except sqlite3.IntegrityError:
                    conn.close()
                    return self._json(409, {"error": "该昵称刚刚被注册，请直接登录",
                                            "code": "exists"})
                self._uid_val = uid
                self._cookie_uid = uid
                self._touch_visitor(conn, uid, display)
                self._audit(conn, uid, "account_register",
                            detail=("旧账号首次设置密码并找回" if legacy else "注册新账号"),
                            nickname=display)
                conn.commit()
                conn.close()
                return self._json(200, {"ok": True, "uid": uid, "nickname": display,
                                        "logged_in": True, "created": True,
                                        "claimed_legacy": bool(legacy)})

            if method == "POST" and path == "/api/auth/logout":
                self._body_json()  # 必须读掉请求体，否则 keep-alive 下一请求会变成 "{}GET" → 501
                uid = self._uid(False)
                if uid:
                    conn = connect()
                    acc = get_account(conn, uid)
                    self._audit(conn, uid, "account_logout", detail="退出登录",
                                nickname=acc["nickname"] if acc else "")
                    conn.commit()
                    conn.close()
                self._uid_val = None
                self._cookie_uid = ""
                return self._json(200, {"ok": True, "logged_in": False})

            m = re.match(r"^/api/invite/([A-Za-z0-9_-]{4,64})$", path)
            if method == "GET" and m:
                conn = connect()
                ev = conn.execute("SELECT * FROM events WHERE invite_token=?", (m.group(1),)).fetchone()
                if not ev:
                    conn.close()
                    return self._err(404, "邀请链接无效或已失效")
                owner = conn.execute(
                    "SELECT nickname FROM event_members WHERE event_id=? AND role='owner'"
                    " ORDER BY joined_at ASC LIMIT 1", (ev["id"],)).fetchone()
                nmem = conn.execute("SELECT COUNT(*) c FROM event_members WHERE event_id=?",
                                    (ev["id"],)).fetchone()["c"]
                conn.close()
                return self._json(200, {"event_name": ev["name"], "date": ev["date"],
                                        "owner_nickname": owner["nickname"] if owner else "",
                                        "member_count": nmem})

            if method == "GET" and path == "/api/recipes/search":
                q = (qs.get("q") or [""])[0]
                page = _int((qs.get("page") or [1])[0]) or 1
                page_size = _int((qs.get("page_size") or qs.get("limit") or [20])[0]) or 20
                uid = self._uid(True)
                conn = connect()
                allowed = set(my_event_ids(conn, uid))
                res = search_recipes_page(conn, q, page, page_size, allowed_events=allowed)
                conn.close()
                return self._json(200, {"q": q, "count": len(res["results"]),
                                        "total": res["total"], "page": res["page"],
                                        "page_size": res["page_size"],
                                        "has_more": res["has_more"],
                                        "results": res["results"]})

            m = re.match(r"^/api/recipes/(\d+)$", path)
            if method == "GET" and m:
                conn = connect()
                r = conn.execute("SELECT * FROM recipes WHERE id=?", (int(m.group(1)),)).fetchone()
                if not r:
                    conn.close()
                    return self._err(404, "食谱不存在")
                uid = self._uid(False)
                if r["source"] == "local":
                    mem = get_member(conn, r["owner_event_id"], uid)
                    if not mem:
                        conn.close()
                        return self._err(404, "食谱不存在")
                out = _row_recipe_brief(r)
                eid = _int((qs.get("event_id") or [None])[0])
                out["in_event"] = bool(eid and get_member(conn, eid, uid) and conn.execute(
                    "SELECT 1 FROM event_dishes WHERE event_id=? AND recipe_id=?",
                    (eid, r["id"])).fetchone())
                conn.close()
                return self._json(200, out)

            if method == "GET" and path == "/api/recipes/recent":
                conn = connect()
                uid = self._uid(False)
                eids = my_event_ids(conn, uid)
                rows = []
                if eids:
                    ph = ",".join("?" * len(eids))
                    rows = conn.execute(
                        f"SELECT * FROM recipes WHERE source='local' AND owner_event_id IN ({ph})"
                        " ORDER BY id DESC LIMIT 20", eids).fetchall()
                conn.close()
                return self._json(200, {"results": [_row_recipe_brief(r) for r in rows]})

            m = re.match(r"^/api/events/(\d+)/ingredients$", path)
            if method == "GET" and m:
                conn = connect()
                eid = int(m.group(1))
                mem, uid = self._require_member(conn, eid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                agg = aggregate_event(conn, eid, with_checks=False)
                conn.close()
                return self._json(200, agg)

            m = re.match(r"^/api/events/(\d+)/shopping$", path)
            if method == "GET" and m:
                conn = connect()
                eid = int(m.group(1))
                mem, uid = self._require_member(conn, eid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                agg = aggregate_event(conn, eid, with_checks=True)
                conn.close()
                return self._json(200, agg)

            m = re.match(r"^/api/events/(\d+)/shopping/export$", path)
            if method == "GET" and m:
                conn = connect()
                eid = int(m.group(1))
                mem, uid = self._require_member(conn, eid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                text, _ = export_shopping_text(conn, eid)
                conn.close()
                return self._send(200, text.encode("utf-8"), "text/plain; charset=utf-8")

            if method == "POST" and path == "/api/events":
                data = self._body_json()
                name = self._clean_str(data.get("name"), 30)
                dt = self._clean_str(data.get("date"), 10)
                nickname = self._clean_str(data.get("nickname"), 16)
                if not name:
                    return self._err(400, "聚会名称不能为空")
                if not nickname:
                    return self._err(400, "请先起一个昵称")
                if dt and not re.match(r"^\d{4}-\d{2}-\d{2}$", dt):
                    return self._err(400, "日期格式应为 YYYY-MM-DD")
                uid = self._uid(True)
                conn = connect()
                token = secrets.token_urlsafe(9)
                cur = conn.execute(
                    "INSERT INTO events(name,date,created_at,owner_uid,invite_token)"
                    " VALUES(?,?,?,?,?)", (name, dt, _now(), uid, token))
                eid = cur.lastrowid
                conn.execute(
                    "INSERT INTO event_members(event_id,uid,nickname,role,joined_at)"
                    " VALUES(?,?,?,?,?)", (eid, uid, nickname, "owner", _now()))
                self._audit(conn, uid, "event_create", eid,
                            f"创建家宴「{name}」（{dt or '未定日期'}），昵称 {nickname}", nickname)
                conn.commit()
                payload = event_payload(conn, eid, uid)
                conn.close()
                return self._json(200, payload)

            if method == "POST" and path == "/api/join":
                data = self._body_json()
                token = self._clean_str(data.get("token"), 64)
                nickname = self._clean_str(data.get("nickname"), 16)
                if not nickname:
                    return self._err(400, "请先起一个昵称")
                if not token:
                    return self._err(400, "邀请链接无效")
                uid = self._uid(True)
                conn = connect()
                ev = conn.execute("SELECT * FROM events WHERE invite_token=?", (token,)).fetchone()
                if not ev:
                    conn.close()
                    return self._err(404, "邀请链接无效或已失效")
                existing = get_member(conn, ev["id"], uid)
                if existing:
                    role = existing["role"]
                    conn.execute("UPDATE event_members SET nickname=? WHERE event_id=? AND uid=?",
                                 (nickname, ev["id"], uid))
                else:
                    role = "member"
                    # 旧家宴没有归属人：第一个凭邀请链接加入的人成为创建人
                    if not ev["owner_uid"]:
                        role = "owner"
                        conn.execute("UPDATE events SET owner_uid=? WHERE id=?", (uid, ev["id"]))
                    conn.execute(
                        "INSERT INTO event_members(event_id,uid,nickname,role,joined_at)"
                        " VALUES(?,?,?,?,?)", (ev["id"], uid, nickname, role, _now()))
                self._audit(conn, uid, "event_join", ev["id"],
                            f"凭邀请链接加入，昵称 {nickname}（{role}）", nickname)
                conn.commit()
                payload = event_payload(conn, ev["id"], uid)
                conn.close()
                return self._json(200, payload)

            m = re.match(r"^/api/events/(\d+)/invite/rotate$", path)
            if method == "POST" and m:
                self._body_json()
                eid = int(m.group(1))
                conn = connect()
                mem, uid = self._require_member(conn, eid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                if mem["role"] != "owner":
                    conn.close()
                    return self._err(403, "只有创建人可以重置邀请链接")
                token = secrets.token_urlsafe(9)
                conn.execute("UPDATE events SET invite_token=? WHERE id=?", (token, eid))
                self._audit(conn, uid, "invite_rotate", eid, "重置邀请链接", mem["nickname"])
                conn.commit()
                payload = event_payload(conn, eid, uid)
                conn.close()
                return self._json(200, payload)

            if method == "POST" and path == "/api/uploads":
                data = self._body_json(MAX_UPLOAD_BODY)
                uid = self._uid(False)
                if not uid:
                    return self._err(403, "请先登录")
                conn = connect()
                known = conn.execute("SELECT 1 FROM visitors WHERE uid=?", (uid,)).fetchone()
                conn.close()
                if not known:
                    return self._err(403, "请先登录")
                data_url = str(data.get("data_url") or "")
                m = re.match(
                    r"^data:(image/(?:jpeg|jpg|png|webp));base64,([A-Za-z0-9+/=\r\n]+)$",
                    data_url)
                if not m:
                    return self._err(400, "图片格式不支持，请用 JPG/PNG/WebP")
                mime = m.group(1)
                try:
                    raw = base64.b64decode(m.group(2))
                except Exception:
                    return self._err(400, "图片内容无法解析")
                if not raw:
                    return self._err(400, "图片内容为空")
                if len(raw) > 4 * 1024 * 1024:
                    return self._err(413, "图片太大，请压缩到 4MB 以内")
                if mime in ("image/jpeg", "image/jpg"):
                    ext = "jpg"
                    ok = raw[:3] == b"\xff\xd8\xff"
                elif mime == "image/png":
                    ext = "png"
                    ok = raw[:8] == b"\x89PNG\r\n\x1a\n"
                else:
                    ext = "webp"
                    ok = raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
                if not ok:
                    return self._err(400, "图片文件与格式不符")
                up_dir = os.path.join(STATIC_IMG_DIR, "uploads")
                os.makedirs(up_dir, exist_ok=True)
                fn = f"{uid[:6]}-{secrets.token_hex(8)}.{ext}"
                with open(os.path.join(up_dir, fn), "wb") as f:
                    f.write(raw)
                return self._json(200, {"url": "/img/uploads/" + fn})

            if method == "POST" and path == "/api/recipes":
                data = self._body_json()
                name = self._clean_str(data.get("name"), 40)
                author = self._clean_str(data.get("author"), 20, "家人") or "家人"
                ings = self._clean_list(data.get("ingredients"), 40, 80)
                steps = self._clean_list(data.get("steps"), 60, 600)
                eid = _int(data.get("event_id"))
                src_id = _int(data.get("from_recipe_id"))
                replace_dish_id = _int(data.get("replace_dish_id"))
                try:
                    servings = float(data.get("servings") or 1)
                except Exception:
                    servings = 1
                if not name:
                    return self._err(400, "菜名不能为空")
                if not ings:
                    return self._err(400, "至少填 1 条食材（每行一条，如：500克五花肉）")
                if not (0.25 <= servings <= 50):
                    return self._err(400, "份数需在 0.25–50 之间")
                if not src_id:
                    return self._err(403, "已关闭自行新增食谱，请从菜谱库选一道菜编辑后加入家宴")
                uid = self._uid(False)
                if not uid or eid is None:
                    return self._err(403, "请先创建或加入家宴")
                conn = connect()
                mem = get_member(conn, eid, uid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                orig = None
                if src_id:
                    orig = conn.execute("SELECT * FROM recipes WHERE id=?", (src_id,)).fetchone()
                    if not orig or (orig["source"] == "local"
                                    and not get_member(conn, orig["owner_event_id"], uid)):
                        conn.close()
                        return self._err(404, "原食谱不存在")
                replace_dish = None
                if replace_dish_id:
                    replace_dish = conn.execute(
                        "SELECT * FROM event_dishes WHERE id=? AND event_id=?",
                        (replace_dish_id, eid)).fetchone()
                    if not replace_dish:
                        conn.close()
                        return self._err(404, "家宴里没有这道菜")
                    if not orig or replace_dish["recipe_id"] != orig["id"]:
                        conn.close()
                        return self._err(400, "替换目标与原食谱不一致")
                    if orig["source"] == "local" and orig["owner_uid"] != uid:
                        conn.close()
                        return self._err(403, "只有提交者可以编辑这道食谱")
                desc_in = "description" in data
                desc = self._clean_str(data.get("description"), 200)
                tips_in = "tips" in data
                img_in = "image" in data
                si_in = "step_images" in data
                tips_val = self._clean_str(data.get("tips"), 2000) if tips_in else ""
                detail_json = None
                dish = ""
                image = ""
                heat = 0
                adapted_from = None
                if orig:
                    adapted_from = orig["id"]
                    # 未编辑字段原样保留：图片/作者/描述/菜系/热度/详情（小贴士、步骤图、评分、原帖链接等）
                    dish = orig["dish"] or ""
                    author = orig["author"] or author
                    if not desc_in:
                        desc = orig["description"] or ""
                    heat = orig["heat"] or 0
                    detail_json, image, err = _update_recipe_detail(
                        orig, ings, steps, tips_in, tips_val, si_in,
                        data.get("step_images"), img_in, data.get("image"))
                    if err:
                        conn.close()
                        return self._err(400, err)
                elif img_in:
                    new_img = _clean_img_path(data.get("image"))
                    if new_img is None:
                        conn.close()
                        return self._err(400, "图片地址不合法")
                    image = new_img
                blob = " ".join([name, desc, author, " ".join(ings), " ".join(steps)]).lower()[:4000]
                cur = conn.execute(
                    "INSERT INTO recipes(source,name,dish,description,author,ingredients,steps,"
                    "search_blob,created_at,image,detail_json,adapted_from,owner_uid,"
                    "owner_event_id,heat)"
                    " VALUES('local',?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (name, dish, desc, author,
                     json.dumps(ings, ensure_ascii=False),
                     json.dumps(steps, ensure_ascii=False), blob, _now(),
                     image, detail_json, adapted_from, uid, eid, heat))
                rid = cur.lastrowid
                _upsert_search_doc(conn, rid)
                if replace_dish:
                    conn.execute(
                        "UPDATE event_dishes SET recipe_id=?, servings=?, added_by=? WHERE id=?",
                        (rid, servings,
                         replace_dish["added_by"] or mem["nickname"], replace_dish["id"]))
                else:
                    conn.execute(
                        "INSERT INTO event_dishes(event_id,recipe_id,servings,added_by,"
                        " created_at, sort_order)"
                        " VALUES(?,?,?,?,?,"
                        " (SELECT COALESCE(MAX(sort_order),0)+1 FROM event_dishes WHERE event_id=?))"
                        " ON CONFLICT(event_id,recipe_id) DO UPDATE SET"
                        " servings=excluded.servings, added_by=excluded.added_by",
                        (eid, rid, servings, mem["nickname"], _now(), eid))
                self._audit(conn, uid, "recipe_submit", eid,
                            f"投稿「{name}」{len(ings)} 样食材"
                            + (f"（改编自 #{orig['id']}）" if orig else "")
                            + ("（替换家宴原菜）" if replace_dish else ""), mem["nickname"])
                conn.commit()
                payload = event_payload(conn, eid, uid)
                conn.close()
                return self._json(200, {"recipe_id": rid, **payload})

            m = re.match(r"^/api/recipes/(\d+)$", path)
            if method == "POST" and m:
                rid = int(m.group(1))
                data = self._body_json()
                name = self._clean_str(data.get("name"), 40)
                ings = self._clean_list(data.get("ingredients"), 40, 80)
                steps = self._clean_list(data.get("steps"), 60, 600)
                if not name:
                    return self._err(400, "菜名不能为空")
                if not ings:
                    return self._err(400, "至少填 1 条食材（每行一条，如：500克五花肉）")
                servings_val = None
                if "servings" in data:
                    try:
                        servings_val = float(data.get("servings"))
                    except Exception:
                        return self._err(400, "份数不合法")
                    if not (0.25 <= servings_val <= 50):
                        return self._err(400, "份数需在 0.25–50 之间")
                uid = self._uid(False)
                if not uid:
                    return self._err(403, "请先登录")
                conn = connect()
                orig = conn.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone()
                if not orig:
                    conn.close()
                    return self._err(404, "食谱不存在")
                if (orig["source"] != "local" or not orig["owner_uid"]
                        or orig["owner_uid"] != uid):
                    conn.close()
                    return self._err(403, "只有提交者可以编辑这道食谱")
                eid = _int(data.get("event_id")) or _int(orig["owner_event_id"])
                if orig["owner_event_id"] and eid != orig["owner_event_id"]:
                    conn.close()
                    return self._err(403, "这道菜只属于原家宴，不能带到其它家宴")
                mem = get_member(conn, eid, uid) if eid else None
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                desc_in = "description" in data
                desc = self._clean_str(data.get("description"), 200)
                if not desc_in:
                    desc = orig["description"] or ""
                tips_in = "tips" in data
                img_in = "image" in data
                si_in = "step_images" in data
                tips_val = self._clean_str(data.get("tips"), 2000) if tips_in else ""
                detail_json, image, err = _update_recipe_detail(
                    orig, ings, steps, tips_in, tips_val, si_in,
                    data.get("step_images"), img_in, data.get("image"))
                if err:
                    conn.close()
                    return self._err(400, err)
                blob = " ".join([name, desc, orig["author"] or "", " ".join(ings),
                                 " ".join(steps)]).lower()[:4000]
                conn.execute(
                    "UPDATE recipes SET name=?, description=?, ingredients=?, steps=?,"
                    " search_blob=?, image=?, detail_json=? WHERE id=?",
                    (name, desc, json.dumps(ings, ensure_ascii=False),
                     json.dumps(steps, ensure_ascii=False), blob, image, detail_json, rid))
                if servings_val is not None:
                    conn.execute(
                        "UPDATE event_dishes SET servings=? WHERE event_id=? AND recipe_id=?",
                        (servings_val, eid, rid))
                _upsert_search_doc(conn, rid)
                self._audit(conn, uid, "recipe_edit", eid,
                            f"编辑已提交食谱「{name}」{len(ings)} 样食材", mem["nickname"])
                conn.commit()
                payload = event_payload(conn, eid, uid)
                conn.close()
                return self._json(200, {"recipe_id": rid, **payload})

            m = re.match(r"^/api/events/(\d+)/dishes$", path)
            if method == "POST" and m:
                eid = int(m.group(1))
                data = self._body_json()
                rid = _int(data.get("recipe_id"))
                try:
                    servings = float(data.get("servings") or 1)
                except Exception:
                    servings = 1
                if not (0.25 <= servings <= 50):
                    return self._err(400, "份数需在 0.25–50 之间")
                conn = connect()
                mem, uid = self._require_member(conn, eid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                rec = conn.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone() if rid else None
                if not rec or (rec["source"] == "local"
                               and (rec["owner_event_id"] != eid
                                    or not get_member(conn, rec["owner_event_id"], uid))):
                    conn.close()
                    return self._err(404, "食谱不存在")
                conn.execute(
                    "INSERT INTO event_dishes(event_id,recipe_id,servings,added_by,"
                    " created_at, sort_order)"
                    " VALUES(?,?,?,?,?,"
                    " (SELECT COALESCE(MAX(sort_order),0)+1 FROM event_dishes WHERE event_id=?))"
                    " ON CONFLICT(event_id,recipe_id) DO UPDATE SET"
                    " servings=excluded.servings, added_by=excluded.added_by",
                    (eid, rid, servings, mem["nickname"], _now(), eid))
                self._audit(conn, uid, "dish_add", eid,
                            f"加入「{rec['name']}」×{servings:g} 份", mem["nickname"])
                conn.commit()
                payload = event_payload(conn, eid, uid)
                conn.close()
                return self._json(200, payload)

            m = re.match(r"^/api/events/(\d+)/dishes/reorder$", path)
            if method == "POST" and m:
                eid = int(m.group(1))
                data = self._body_json()
                conn = connect()
                mem, uid = self._require_member(conn, eid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                raw_ids = data.get("dish_ids")
                if not isinstance(raw_ids, list) or not raw_ids:
                    conn.close()
                    return self._err(400, "dish_ids 不能为空")
                try:
                    ids = [int(x) for x in raw_ids]
                except Exception:
                    conn.close()
                    return self._err(400, "dish_ids 不合法")
                if len(set(ids)) != len(ids):
                    conn.close()
                    return self._err(400, "dish_ids 有重复")
                cur_ids = {r["id"] for r in conn.execute(
                    "SELECT id FROM event_dishes WHERE event_id=?", (eid,)).fetchall()}
                if set(ids) != cur_ids:
                    conn.close()
                    return self._err(400, "菜单已变化，请刷新后重试")
                for i, did in enumerate(ids):
                    conn.execute(
                        "UPDATE event_dishes SET sort_order=? WHERE id=? AND event_id=?",
                        (i + 1, did, eid))
                self._audit(conn, uid, "dish_reorder", eid,
                            f"拖动调整菜单顺序（{len(ids)} 道菜）", mem["nickname"])
                conn.commit()
                payload = event_payload(conn, eid, uid)
                conn.close()
                return self._json(200, payload)

            m = re.match(r"^/api/event_dishes/(\d+)$", path)
            if m:
                did = int(m.group(1))
                conn = connect()
                row = conn.execute("SELECT * FROM event_dishes WHERE id=?", (did,)).fetchone()
                if not row:
                    conn.close()
                    return self._err(404, "菜品不存在")
                mem, uid = self._require_member(conn, row["event_id"])
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                rn = conn.execute("SELECT name FROM recipes WHERE id=?",
                                  (row["recipe_id"],)).fetchone()
                rname = rn["name"] if rn else f"#{row['recipe_id']}"
                if method == "DELETE":
                    conn.execute("DELETE FROM event_dishes WHERE id=?", (did,))
                    self._audit(conn, uid, "dish_remove", row["event_id"],
                                f"移出「{rname}」", mem["nickname"])
                    conn.commit()
                    payload = event_payload(conn, row["event_id"], uid)
                    conn.close()
                    return self._json(200, payload)
                if method == "POST":
                    data = self._body_json()
                    try:
                        servings = float(data.get("servings"))
                    except Exception:
                        conn.close()
                        return self._err(400, "份数不合法")
                    if not (0.25 <= servings <= 50):
                        conn.close()
                        return self._err(400, "份数需在 0.25–50 之间")
                    conn.execute("UPDATE event_dishes SET servings=? WHERE id=?", (servings, did))
                    self._audit(conn, uid, "dish_servings", row["event_id"],
                                f"「{rname}」份数改为 {servings:g} 份", mem["nickname"])
                    conn.commit()
                    payload = event_payload(conn, row["event_id"], uid)
                    conn.close()
                    return self._json(200, payload)

            m = re.match(r"^/api/events/(\d+)/shopping/toggle$", path)
            if method == "POST" and m:
                eid = int(m.group(1))
                data = self._body_json()
                key = self._clean_str(data.get("key"), 120)
                checked = bool(data.get("checked"))
                if not key:
                    return self._err(400, "缺少 item key")
                conn = connect()
                mem, uid = self._require_member(conn, eid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                if checked:
                    conn.execute(
                        "INSERT INTO shopping_checks(event_id,item_key,checked,updated_at) VALUES(?,?,1,?)"
                        " ON CONFLICT(event_id,item_key) DO UPDATE SET checked=1, updated_at=excluded.updated_at",
                        (eid, key, _now()))
                else:
                    conn.execute("DELETE FROM shopping_checks WHERE event_id=? AND item_key=?", (eid, key))
                self._audit(conn, uid, "shopping_toggle", eid,
                            f"{key} {'已买' if checked else '取消已买'}", mem["nickname"])
                conn.commit()
                agg = aggregate_event(conn, eid, with_checks=True)
                conn.close()
                return self._json(200, agg)

            m = re.match(r"^/api/events/(\d+)/shopping/reset$", path)
            if method == "POST" and m:
                self._body_json()
                eid = int(m.group(1))
                conn = connect()
                mem, uid = self._require_member(conn, eid)
                if not mem:
                    conn.close()
                    return self._err(403, "没有权限访问这个家宴")
                conn.execute("DELETE FROM shopping_checks WHERE event_id=?", (eid,))
                self._audit(conn, uid, "shopping_reset", eid, "清空采购勾选", mem["nickname"])
                conn.commit()
                agg = aggregate_event(conn, eid, with_checks=True)
                conn.close()
                return self._json(200, agg)

            # ---------------- 管理后台 API ----------------
            if method == "POST" and path == "/api/admin/login":
                data = self._body_json()
                username = self._clean_str(data.get("username"), 40)
                password = str(data.get("password") or "")
                conn = connect()
                if not (secrets.compare_digest(username, ADMIN_USER) and
                        secrets.compare_digest(password, ADMIN_PASS)):
                    self._audit(conn, "admin", "admin_login_fail", None,
                                f"登录失败：用户名 {username}")
                    conn.commit()
                    conn.close()
                    time.sleep(0.3)
                    return self._err(401, "账号或密码错误")
                token = secrets.token_urlsafe(24)
                now = datetime.now()
                conn.execute(
                    "INSERT INTO admin_sessions(token,created_at,expires_at) VALUES(?,?,?)",
                    (token, now.strftime("%Y-%m-%d %H:%M:%S"),
                     (now + timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")))
                self._audit(conn, "admin", "admin_login_ok", None, f"管理员登录：{username}")
                conn.commit()
                conn.close()
                self._cookie_admin = token
                return self._json(200, {"ok": True, "username": username})

            if method == "POST" and path == "/api/admin/logout":
                self._body_json()
                conn = connect()
                tok = self._admin_token()
                if tok:
                    conn.execute("DELETE FROM admin_sessions WHERE token=?", (tok,))
                    conn.commit()
                conn.close()
                self._cookie_admin = ""
                return self._json(200, {"ok": True})

            if path.startswith("/api/admin/"):
                conn = connect()
                if not self._require_admin(conn):
                    conn.close()
                    return self._err(401, "请先登录管理后台")

                if method == "GET" and path == "/api/admin/overview":
                    c = conn
                    today = datetime.now().strftime("%Y-%m-%d")
                    recent = [dict(r) for r in c.execute(
                        "SELECT a.id,a.ts,a.uid,a.nickname,a.action,a.event_id,a.detail,a.ip,"
                        " e.name AS event_name FROM audit_log a"
                        " LEFT JOIN events e ON e.id=a.event_id"
                        " ORDER BY a.id DESC LIMIT 20")]
                    out = {
                        "visitors": c.execute("SELECT COUNT(*) c FROM visitors").fetchone()["c"],
                        "events": c.execute("SELECT COUNT(*) c FROM events").fetchone()["c"],
                        "members": c.execute("SELECT COUNT(*) c FROM event_members").fetchone()["c"],
                        "local_recipes": c.execute(
                            "SELECT COUNT(*) c FROM recipes WHERE source='local'").fetchone()["c"],
                        "audit": c.execute("SELECT COUNT(*) c FROM audit_log").fetchone()["c"],
                        "xcf_recipes": c.execute(
                            "SELECT COUNT(*) c FROM recipes WHERE source='xcf'").fetchone()["c"],
                        "today_actions": c.execute(
                            "SELECT COUNT(*) c FROM audit_log WHERE ts LIKE ?",
                            (today + "%",)).fetchone()["c"],
                        "recent": recent,
                    }
                    conn.close()
                    return self._json(200, out)

                if method == "GET" and path == "/api/admin/visitors":
                    limit = min(_int((qs.get("limit") or [200])[0]) or 200, 500)
                    rows = conn.execute(
                        "SELECT v.uid, v.nickname, v.first_seen, v.last_seen, v.last_ip, v.last_ua,"
                        " (SELECT GROUP_CONCAT(DISTINCT m.nickname) FROM event_members m"
                        "   WHERE m.uid=v.uid) AS member_nicks,"
                        " (SELECT COUNT(*) FROM event_members m WHERE m.uid=v.uid AND m.role='owner') AS owned,"
                        " (SELECT COUNT(*) FROM event_members m WHERE m.uid=v.uid) AS joined,"
                        " (SELECT COUNT(*) FROM recipes r WHERE r.owner_uid=v.uid) AS recipes_cnt,"
                        " (SELECT COUNT(*) FROM audit_log a WHERE a.uid=v.uid) AS actions_cnt"
                        " FROM visitors v ORDER BY v.last_seen DESC, v.first_seen DESC LIMIT ?",
                        (limit,)).fetchall()
                    conn.close()
                    return self._json(200, {"count": len(rows), "items": [dict(r) for r in rows]})

                m = re.match(r"^/api/admin/visitors/([a-f0-9]{32})$", path)
                if method == "GET" and m:
                    uid2 = m.group(1)
                    v = conn.execute("SELECT * FROM visitors WHERE uid=?", (uid2,)).fetchone()
                    if not v:
                        conn.close()
                        return self._err(404, "访客不存在")
                    memberships = [dict(r) for r in conn.execute(
                        "SELECT e.id, e.name, e.date, e.created_at, m.role, m.nickname, m.joined_at"
                        " FROM event_members m JOIN events e ON e.id=m.event_id"
                        " WHERE m.uid=? ORDER BY m.joined_at", (uid2,))]
                    created = [dict(r) for r in conn.execute(
                        "SELECT id, name, date, created_at, invite_token FROM events"
                        " WHERE owner_uid=? ORDER BY id DESC", (uid2,))]
                    recipes = [dict(r) for r in conn.execute(
                        "SELECT id, name, author, description, created_at, owner_event_id,"
                        " ingredients, steps FROM recipes WHERE owner_uid=? ORDER BY id DESC",
                        (uid2,))]
                    for r in recipes:
                        try:
                            r["ingredients"] = json.loads(r["ingredients"])
                            r["steps_count"] = len(json.loads(r["steps"] or "[]"))
                        except Exception:
                            r["steps_count"] = 0
                        r.pop("steps", None)
                    acts = [dict(r) for r in conn.execute(
                        "SELECT a.id,a.ts,a.action,a.event_id,a.detail,a.ip, e.name AS event_name"
                        " FROM audit_log a LEFT JOIN events e ON e.id=a.event_id"
                        " WHERE a.uid=? ORDER BY a.id DESC LIMIT 100", (uid2,))]
                    conn.close()
                    return self._json(200, {"visitor": dict(v), "memberships": memberships,
                                            "created_events": created, "recipes": recipes,
                                            "audit": acts})

                if method == "GET" and path == "/api/admin/events":
                    rows = conn.execute(
                        "SELECT e.id, e.name, e.date, e.created_at, e.owner_uid, e.invite_token,"
                        " (SELECT COUNT(*) FROM event_members m WHERE m.event_id=e.id) AS members,"
                        " (SELECT COUNT(*) FROM event_dishes d WHERE d.event_id=e.id) AS dishes,"
                        " (SELECT COUNT(*) FROM recipes r WHERE r.owner_event_id=e.id"
                        "   AND r.source='local') AS local_recipes,"
                        " (SELECT nickname FROM event_members m WHERE m.event_id=e.id"
                        "   AND m.role='owner' ORDER BY joined_at LIMIT 1) AS owner_nickname"
                        " FROM events e ORDER BY e.id DESC").fetchall()
                    conn.close()
                    return self._json(200, {"count": len(rows), "items": [dict(r) for r in rows]})

                m = re.match(r"^/api/admin/events/(\d+)$", path)
                if method == "GET" and m:
                    eid2 = int(m.group(1))
                    ev = conn.execute("SELECT * FROM events WHERE id=?", (eid2,)).fetchone()
                    if not ev:
                        conn.close()
                        return self._err(404, "家宴不存在")
                    members = [dict(r) for r in conn.execute(
                        "SELECT uid, nickname, role, joined_at FROM event_members"
                        " WHERE event_id=? ORDER BY joined_at", (eid2,))]
                    dishes = [dict(r) for r in conn.execute(
                        "SELECT d.id, d.servings, d.added_by, d.created_at, r.id AS recipe_id,"
                        " r.name, r.source, r.xcf_id FROM event_dishes d"
                        " JOIN recipes r ON r.id=d.recipe_id WHERE d.event_id=?"
                        " ORDER BY d.id", (eid2,))]
                    recipes = [dict(r) for r in conn.execute(
                        "SELECT id, name, author, created_at, owner_uid, ingredients FROM recipes"
                        " WHERE owner_event_id=? AND source='local' ORDER BY id DESC", (eid2,))]
                    for r in recipes:
                        try:
                            r["ingredients"] = json.loads(r["ingredients"])
                        except Exception:
                            r["ingredients"] = []
                    acts = [dict(r) for r in conn.execute(
                        "SELECT a.id,a.ts,a.uid,a.nickname,a.action,a.detail,a.ip"
                        " FROM audit_log a WHERE a.event_id=? ORDER BY a.id DESC LIMIT 100",
                        (eid2,))]
                    conn.close()
                    return self._json(200, {"event": dict(ev), "members": members,
                                            "dishes": dishes, "recipes": recipes,
                                            "audit": acts})

                if method == "GET" and path == "/api/admin/recipes":
                    limit = min(_int((qs.get("limit") or [200])[0]) or 200, 500)
                    rows = conn.execute(
                        "SELECT r.id, r.name, r.author, r.description, r.created_at, r.owner_uid,"
                        " r.owner_event_id, r.adapted_from, r.ingredients, r.steps,"
                        " e.name AS event_name,"
                        " (SELECT nickname FROM event_members m WHERE m.event_id=r.owner_event_id"
                        "   AND m.uid=r.owner_uid) AS owner_nickname"
                        " FROM recipes r LEFT JOIN events e ON e.id=r.owner_event_id"
                        " WHERE r.source='local' ORDER BY r.id DESC LIMIT ?", (limit,)).fetchall()
                    items = []
                    for r in rows:
                        d2 = dict(r)
                        try:
                            d2["ingredients"] = json.loads(d2["ingredients"])
                        except Exception:
                            d2["ingredients"] = []
                        try:
                            d2["steps_count"] = len(json.loads(d2["steps"] or "[]"))
                        except Exception:
                            d2["steps_count"] = 0
                        d2.pop("steps", None)
                        items.append(d2)
                    conn.close()
                    return self._json(200, {"count": len(items), "items": items})

                if method == "GET" and path == "/api/admin/audit":
                    limit = min(_int((qs.get("limit") or [200])[0]) or 200, 500)
                    uid_f = (qs.get("uid") or [""])[0].strip()
                    eid_f = _int((qs.get("event_id") or [None])[0])
                    act_f = (qs.get("action") or [""])[0].strip()
                    before = _int((qs.get("before_id") or [None])[0])
                    where, params = [], []
                    if uid_f:
                        where.append("a.uid=?"); params.append(uid_f)
                    if eid_f is not None:
                        where.append("a.event_id=?"); params.append(eid_f)
                    if act_f:
                        where.append("a.action=?"); params.append(act_f)
                    if before:
                        where.append("a.id<?"); params.append(before)
                    wsql = (" WHERE " + " AND ".join(where)) if where else ""
                    rows = conn.execute(
                        "SELECT a.id,a.ts,a.uid,a.nickname,a.action,a.event_id,a.detail,a.ip,"
                        " e.name AS event_name FROM audit_log a"
                        " LEFT JOIN events e ON e.id=a.event_id" + wsql +
                        " ORDER BY a.id DESC LIMIT ?", params + [limit]).fetchall()
                    conn.close()
                    return self._json(200, {"count": len(rows), "items": [dict(r) for r in rows]})

                conn.close()
                return self._err(404, "管理接口不存在")

            return self._err(404, "接口不存在")
        except ValueError as e:
            self._err(400, str(e))
        except BrokenPipeError:
            pass
        except Exception as e:  # pragma: no cover
            sys.stderr.write(f"[jiayan] error {method} {self.path}: {e!r}\n")
            try:
                self._err(500, "服务器内部错误")
            except Exception:
                pass


def main():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    ensure_db()
    threading.Thread(target=_warm_docs, daemon=True).start()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    httpd.daemon_threads = True
    print(f"[jiayan] listening http://{HOST}:{PORT} db={DB_PATH} version={VERSION}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
