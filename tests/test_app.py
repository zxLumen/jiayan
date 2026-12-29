#!/usr/bin/env python3
"""家宴测试：食材解析 / 汇总 / HTTP 全链路（零依赖 unittest）。"""
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="jiayan-test-")
os.environ["JIAYAN_DB"] = os.path.join(TMP, "test.db")
os.environ["JIAYAN_CORPUS"] = os.path.join(TMP, "none.jsonl.gz")
os.environ["JIAYAN_ENRICHED"] = os.path.join(TMP, "none_enriched.jsonl.gz")
os.environ["JIAYAN_FULL_MAP"] = os.path.join(TMP, "none_map.jsonl")
os.environ["JIAYAN_FULL_DETAILS"] = os.path.join(TMP, "none_details.jsonl")
os.environ["JIAYAN_FRESH_APPSEARCH"] = os.path.join(TMP, "none_appsearch.jsonl.gz")
os.environ["JIAYAN_FRESH_CATALOG"] = os.path.join(TMP, "none_catalog.txt")
os.environ["JIAYAN_FRESH_DETAILS"] = os.path.join(TMP, "none_fresh_details.jsonl.gz")
os.environ["JIAYAN_FRESH_RANK"] = os.path.join(TMP, "none_rank_cards.jsonl.gz")
os.environ["JIAYAN_PORT"] = "0"
import server as J  # noqa: E402


class ParseTest(unittest.TestCase):
    def p(self, raw):
        return J.parse_ingredient(raw)

    def test_mass_units(self):
        r = self.p("500克五花肉")
        self.assertEqual((r["name"], r["basis"], r["qty"]), ("五花肉", "mass", 500.0))
        r = self.p("1kg羊肉")
        self.assertEqual((r["name"], r["qty"]), ("羊肉", 1000.0))
        r = self.p("1斤排骨")
        self.assertEqual((r["name"], r["qty"]), ("排骨", 500.0))
        r = self.p("二两生姜")
        self.assertEqual((r["name"], r["qty"], r["basis"]), ("生姜", 100.0, "mass"))
        r = self.p("250g 面粉")
        self.assertEqual((r["name"], r["qty"]), ("面粉", 250.0))

    def test_trailing_qty(self):
        r = self.p("五花肉 500克")
        self.assertEqual((r["name"], r["basis"], r["qty"]), ("五花肉", "mass", 500.0))
        r = self.p("盐 3克")
        self.assertEqual((r["name"], r["qty"]), ("盐", 3.0))
        r = self.p("生抽 1汤匙")
        self.assertEqual((r["name"], r["basis"], r["qty"], r["unit"]), ("生抽", "u:勺", 1.0, "勺"))

    def test_counts_and_cn_numbers(self):
        r = self.p("2个番茄")
        self.assertEqual((r["name"], r["basis"], r["qty"]), ("番茄", "u:个", 2.0))
        r = self.p("两片姜")
        self.assertEqual((r["name"], r["basis"], r["qty"]), ("姜", "u:片", 2.0))
        r = self.p("半根黄瓜")
        self.assertEqual((r["name"], r["basis"], r["qty"]), ("黄瓜", "u:根", 0.5))
        r = self.p("3瓣蒜")
        self.assertEqual((r["name"], r["qty"]), ("蒜", 3.0))
        r = self.p("1/2个洋葱")
        self.assertEqual((r["name"], r["qty"]), ("洋葱", 0.5))
        r = self.p("2-3个干辣椒")
        self.assertEqual((r["name"], r["qty"]), ("干辣椒", 3.0))

    def test_qualifier_and_note(self):
        r = self.p("适量盐")
        self.assertEqual((r["name"], r["basis"], r["qty"]), ("盐", "qual", None))
        r = self.p("盐 适量")
        self.assertEqual((r["name"], r["basis"]), ("盐", "qual"))
        r = self.p("五花肉（切块）500克")
        self.assertEqual((r["name"], r["qty"]), ("五花肉", 500.0))
        self.assertIn("切块", r["note"])
        r = self.p("清水 少许")
        self.assertEqual((r["name"], r["basis"]), ("清水", "qual"))

    def test_name_starting_with_numeral_not_parsed(self):
        r = self.p("三文鱼")
        self.assertEqual((r["name"], r["basis"]), ("三文鱼", "qual"))
        r = self.p("八角2个")
        self.assertEqual((r["name"], r["qty"], r["basis"]), ("八角", 2.0, "u:个"))

    def test_section_header_skipped(self):
        self.assertIsNone(self.p("【烫种】"))
        self.assertIsNone(self.p("[油酥]"))

    def test_orphan_unit_prefix(self):
        for raw, name in (("克盐", "盐"), ("片姜", "姜"), ("个鸡蛋", "鸡蛋"),
                          ("勺生抽", "生抽"), ("瓣蒜", "蒜"), ("根葱", "葱")):
            r = self.p(raw)
            self.assertEqual((r["name"], r["basis"], r["qty"]), (name, "qual", None), raw)
        # 八角 不是「八」+ 单位；不被误拆
        self.assertEqual(self.p("八角").get("name"), "八角")
        # 「1克左右盐」「2汤勺啤酒」这类写法
        r = self.p("1克左右盐")
        self.assertEqual((r["name"], r["basis"], r["qty"]), ("盐", "mass", 1.0))
        r = self.p("2汤勺啤酒")
        self.assertEqual((r["name"], r["basis"], r["qty"], r["unit"]), ("啤酒", "u:勺", 2.0, "勺"))
        r = self.p("1/8 teaspoon盐")
        self.assertEqual((r["name"], r["basis"], r["qty"]), ("盐", "u:小勺", 0.125))

    def test_classify(self):
        self.assertEqual(J.classify("五花肉"), "肉蛋")
        self.assertEqual(J.classify("鲈鱼"), "水产")
        self.assertEqual(J.classify("番茄"), "蔬菜菌菇")
        self.assertEqual(J.classify("油麦菜"), "蔬菜菌菇")
        self.assertEqual(J.classify("酱油"), "调料干货")
        self.assertEqual(J.classify("玉米淀粉"), "调料干货")
        self.assertEqual(J.classify("苹果"), "水果")
        self.assertEqual(J.classify("粉丝"), "主食豆制品")
        self.assertEqual(J.classify("纸巾"), "其他")


class AggregateTest(unittest.TestCase):
    def test_merge_and_scale(self):
        dishes = [
            {"name": "红烧肉", "servings": 1, "ingredients": ["500克五花肉", "2勺生抽", "适量盐", "1斤土豆"]},
            {"name": "回锅肉", "servings": 1, "ingredients": ["1斤五花肉", "3个青椒", "适量盐"]},
            {"name": "青椒炒蛋", "servings": 2, "ingredients": ["2个青椒", "3个鸡蛋", "500克土豆"]},
        ]
        agg = J.aggregate_dishes(dishes)
        items = {it["key"]: it for it in agg["items"]}
        pork = items["五花肉"]
        self.assertEqual(pork["qty_text"], "1 kg")
        self.assertEqual(len(pork["breakdown"]), 2)
        potato = items["土豆"]
        self.assertEqual(potato["qty_text"], "1.5 kg")  # 500g*1 + 500g*2
        pepper = items["青椒"]
        self.assertEqual(pepper["qty_text"], "7 个")  # 3 + 2*2
        egg = items["鸡蛋"]
        self.assertEqual(egg["qty_text"], "6 个")  # 3*2
        salt = items["盐"]
        self.assertEqual(salt["qty_text"], "适量")
        self.assertEqual(len(salt["breakdown"]), 2)
        self.assertEqual(agg["stats"]["dishes"], 3)
        cats = [it["category"] for it in agg["items"]]
        self.assertEqual(cats, sorted(cats, key=J.CATEGORY_ORDER.index))

    def test_split_compound_and_merge_qual(self):
        dishes = [
            {"name": "可乐鸡翅", "servings": 1, "ingredients": [
                "6个鸡翅", "1瓶可乐", "1勺老抽", "2勺料酒", "1勺生抽", "3片姜", "1根葱"]},
            {"name": "红烧茄子", "servings": 1, "ingredients": [
                "4只长条茄子", "少量蒜蓉，葱末，八角", "适量生抽，老抽，料酒", "少量盐，白糖"]},
        ]
        agg = J.aggregate_dishes(dishes)
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["料酒"]["qty_text"], "2 勺 + 适量")
        self.assertEqual(len(items["料酒"]["breakdown"]), 2)
        self.assertEqual(items["生抽"]["qty_text"], "1 勺 + 适量")
        self.assertEqual(items["老抽"]["qty_text"], "1 勺 + 适量")
        # 蒜蓉→蒜、葱末→葱（与可乐鸡翅的 1 根葱合并）
        self.assertEqual(items["蒜"]["qty_text"], "适量")
        self.assertEqual(items["葱"]["qty_text"], "1 根 + 适量")
        for nm in ("八角", "盐", "白糖"):
            self.assertIn(nm, items)
            self.assertEqual(items[nm]["qty_text"], "适量")
        self.assertEqual(items["长条茄子"]["qty_text"], "4 个")
        self.assertNotIn("生抽，老抽，料酒", items)
        self.assertNotIn("盐，白糖", items)

    def test_normalize_detail_ingredients_covers_all_patterns(self):
        cases = [
            ({"name": "生抽1", "amount": "勺"}, {"name": "生抽", "amount": "1勺"}),
            ({"name": "盐4", "amount": "克"}, {"name": "盐", "amount": "4克"}),
            ({"name": "酱油0.5", "amount": "勺"}, {"name": "酱油", "amount": "0.5勺"}),
            ({"name": "细砂糖1", "amount": "20克"}, {"name": "细砂糖", "amount": "20克"}),
            ({"name": "盐", "amount": "克"}, {"name": "盐", "amount": "适量"}),
            ({"name": "1.花椒", "amount": "2克"}, {"name": "花椒", "amount": "2克"}),
            ({"name": "60克左右的鸡蛋", "amount": "1只"}, {"name": "鸡蛋", "amount": "1只"}),
            ({"name": "生抽", "amount": "小半勺"}, {"name": "生抽", "amount": "0.25勺"}),
            ({"name": "老抽", "amount": "大半勺"}, {"name": "老抽", "amount": "0.75勺"}),
            ({"name": "盐", "amount": "1勺半"}, {"name": "盐", "amount": "1.5勺"}),
            ({"name": "青红椒", "amount": "各1个"}, {"name": "青红椒", "amount": "1个"}),
            ({"name": "花椒", "amount": "十几粒"}, {"name": "花椒", "amount": "15粒"}),
            ({"name": "姜", "amount": "1小块"}, {"name": "姜", "amount": "1小块"}),
            ({"name": "盐", "amount": "根据个人口味"}, {"name": "盐", "amount": "适量"}),
            ({"name": "胡椒粉（或五香粉）", "amount": "可选"},
             {"name": "胡椒粉", "amount": "适量"}),
            ({"name": "主材料：", "amount": "👇"}, None),
            ({"name": "少许盐", "amount": "5克"}, {"name": "盐", "amount": "5克"}),
            ({"name": "五花肉", "amount": "500克左右"}, {"name": "五花肉", "amount": "500克左右"}),
        ]
        for raw, want in cases:
            got = J.normalize_detail_ingredients([raw])
            if want is None:
                self.assertEqual(got, [], raw)
            else:
                self.assertEqual(got, [want], raw)
        # 拼成文本行后，汇总解析能把数量算进对应的食材
        pairs = J.normalize_detail_ingredients([{"name": "生抽1", "amount": "勺"},
                                                {"name": "盐4", "amount": "克"}])
        lines = J.detail_lines_from_ingredients(pairs)
        self.assertEqual(lines, ["1勺生抽", "4克盐"])

    def test_alias_and_orphan_unit_merge(self):
        dishes = [
            {"name": "菜A", "servings": 1, "ingredients": [
                "5克盐", "克盐", "食盐", "2勺糖", "白糖", "姜片", "片姜"]},
            {"name": "菜B", "servings": 1, "ingredients": [
                "大蒜", "3瓣蒜", "瓣蒜", "1个鸡蛋", "个鸡蛋", "油", "食用油"]},
        ]
        agg = J.aggregate_dishes(dishes)
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["盐"]["qty_text"], "5 g + 适量")
        self.assertEqual(len(items["盐"]["breakdown"]), 3)
        self.assertEqual(items["白糖"]["qty_text"], "2 勺 + 适量")
        self.assertEqual(items["姜"]["qty_text"], "适量")
        self.assertEqual(len(items["姜"]["breakdown"]), 2)
        self.assertEqual(items["鸡蛋"]["qty_text"], "1 个 + 适量")
        self.assertEqual(items["食用油"]["qty_text"], "适量")
        self.assertNotIn("大蒜", items)
        self.assertNotIn("糖", items)

    def test_combo_and_prose_filter(self):
        dishes = [{"name": "菜C", "servings": 1, "ingredients": [
            "各10克葱姜蒜", "葱姜", "可以放，也可以不放白芝麻"]}]
        agg = J.aggregate_dishes(dishes)
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["葱"]["qty_text"], "10 g + 适量")
        self.assertEqual(items["姜"]["qty_text"], "10 g + 适量")
        self.assertEqual(items["蒜"]["qty_text"], "10 g")
        for junk in ("白芝麻", "可以放", "也可以不放白芝麻"):
            self.assertNotIn(junk, items)

    def test_unit_alias_and_trailing_digit_names(self):
        dishes = [
            {"name": "可乐鸡翅", "servings": 1, "ingredients": ["1汤匙生抽", "1克左右盐"]},
            {"name": "土豆炖牛肋条", "servings": 1, "ingredients": ["2勺生抽", "4克盐"]},
            {"name": "红烧茄子", "servings": 1, "ingredients": ["生抽1勺", "盐4克", "白糖3克"]},
        ]
        agg = J.aggregate_dishes(dishes)
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["生抽"]["qty_text"], "4 勺")
        self.assertEqual(len(items["生抽"]["breakdown"]), 3)
        self.assertEqual(items["盐"]["qty_text"], "9 g")  # 1g + 4g + 4g
        self.assertEqual(items["白糖"]["qty_text"], "3 g")

    def test_serving_half(self):
        agg = J.aggregate_dishes([{"name": "x", "servings": 0.5, "ingredients": ["2个鸡蛋", "200克面粉"]}])
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["鸡蛋"]["qty_text"], "1 个")
        self.assertEqual(items["面粉"]["qty_text"], "100 g")


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        J.init_db()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), J.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.th = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.th.start()
        cls.uid = None

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def raw_call(self, method, path, body=None, raw=False, uid=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"}
        if uid:
            headers["Cookie"] = f"jy_uid={uid}"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req) as r:
                b = r.read()
                sc = r.headers.get("Set-Cookie") or ""
                m = re.search(r"jy_uid=([a-f0-9]{32})", sc)
                new_uid = m.group(1) if m else uid
                return r.status, (b.decode() if raw else json.loads(b)), new_uid
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read()), uid

    def call(self, method, path, body=None, raw=False):
        st, data, uid = self.raw_call(method, path, body, raw, type(self).uid)
        if uid:
            type(self).uid = uid
        return st, data

    def _insert_recipe(self, name, ingredients, steps, source="xcf", owner_uid=None,
                       owner_event_id=None, detail=None, author="测试作者", desc="",
                       image="", heat=0):
        """测试夹具：直接入库一条菜谱（跳过已关闭的自行新增接口）。"""
        conn = J.connect()
        ings_j = json.dumps(ingredients, ensure_ascii=False)
        steps_j = json.dumps(steps, ensure_ascii=False)
        detail_json = json.dumps(detail, ensure_ascii=False) if detail is not None else None
        blob = " ".join([name, desc, author, " ".join(ingredients), " ".join(steps)]).lower()[:4000]
        cur = conn.execute(
            "INSERT INTO recipes(source,name,dish,description,author,ingredients,steps,"
            "search_blob,created_at,image,detail_json,owner_uid,owner_event_id,heat)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (source, name, "", desc, author, ings_j, steps_j, blob,
             "2026-12-30 00:00:00", image, detail_json, owner_uid, owner_event_id, heat))
        rid = cur.lastrowid
        J._upsert_search_doc(conn, rid)
        conn.close()
        return rid

    def test_1_health_and_state(self):
        st, d = self.call("GET", "/healthz")
        self.assertEqual(st, 200)
        self.assertTrue(d["ok"])
        st, d = self.call("GET", "/api/state")
        self.assertEqual(st, 200)
        # 新访客：没有任何家宴，拿到匿名 uid cookie
        self.assertIsNone(d["event"])
        self.assertEqual(d["events"], [])
        self.assertEqual(d["dishes"], [])
        self.assertTrue(self.uid and len(self.uid) == 32)
        self.assertEqual(d["me"]["uid"], self.uid)
        st, html = self.call("GET", "/", raw=True)
        self.assertEqual(st, 200)
        self.assertIn("家宴", html)

    def test_2_add_dish_and_no_custom_recipe(self):
        st, d = self.call("POST", "/api/events",
                          {"name": "测试宴", "date": "2026-12-30", "nickname": "小王"})
        self.assertEqual(st, 200)
        eid = d["event"]["id"]
        self.assertEqual(d["event"]["role"], "owner")
        self.assertEqual(d["event"]["nickname"], "小王")
        self.assertTrue(d["event"]["invite_token"])
        # 已关闭自行新增食谱：只能从菜谱库选菜，编辑后加入家宴
        st, err = self.call("POST", "/api/recipes", {
            "event_id": eid, "name": "外婆红烧肉", "author": "小王", "servings": 2,
            "ingredients": ["500克五花肉", "适量盐"], "steps": ["焯水", "炖 1 小时"]})
        self.assertEqual(st, 403)
        self.assertIn("关闭", err["error"])
        rid = self._insert_recipe("外婆红烧肉", ["500克五花肉", "适量盐"],
                                  ["焯水", "炖 1 小时"], source="xcf")
        st, d = self.call("POST", f"/api/events/{eid}/dishes",
                          {"recipe_id": rid, "servings": 2, "added_by": "小王"})
        self.assertEqual(st, 200)
        self.assertEqual(len(d["dishes"]), 1)
        self.assertEqual(d["dishes"][0]["added_by"], "小王")
        self.assertEqual(d["dishes"][0]["edit_mode"], "adapt")
        # 重复加同一道菜 → 覆盖份数不重复
        st, d = self.call("POST", f"/api/events/{eid}/dishes",
                          {"recipe_id": rid, "servings": 1, "added_by": "小李"})
        self.assertEqual(st, 200)
        self.assertEqual(len(d["dishes"]), 1)
        self.assertEqual(d["dishes"][0]["servings"], 1)
        self.assertEqual(d["dishes"][0]["added_by"], "小王")  # 服务端用成员昵称
        # 菜谱库可检索到下厨房原谱
        st, r = self.call("GET", "/api/recipes/search?q=" + urllib.parse.quote("外婆红烧肉"))
        self.assertEqual(st, 200)
        self.assertTrue(any(x["name"] == "外婆红烧肉" and x["source"] == "xcf"
                            for x in r["results"]))
        # 调份数 & 删除
        did = d["dishes"][0]["dish_id"]
        st, d = self.call("POST", f"/api/event_dishes/{did}", {"servings": 2})
        self.assertEqual(d["dishes"][0]["servings"], 2)
        st, d = self.call("DELETE", f"/api/event_dishes/{did}")
        self.assertEqual(d["dishes"], [])

    def test_3_full_flow_aggregate_and_shopping(self):
        st, d = self.call("POST", "/api/events",
                          {"name": "年夜饭", "date": "2026-12-31", "nickname": "小李"})
        eid = d["event"]["id"]
        uid = self.uid
        r1 = self._insert_recipe("红烧肉", ["500克五花肉", "2勺生抽", "适量盐"], ["炖"],
                                 source="local", owner_uid=uid, owner_event_id=eid)
        r2 = self._insert_recipe("回锅肉", ["1斤五花肉", "3个青椒", "适量盐"], ["炒"],
                                 source="local", owner_uid=uid, owner_event_id=eid)
        st, d = self.call("POST", f"/api/events/{eid}/dishes", {"recipe_id": r1, "servings": 1})
        self.assertEqual(st, 200)
        st, d = self.call("POST", f"/api/events/{eid}/dishes", {"recipe_id": r2, "servings": 1})
        self.assertEqual(st, 200)
        st, agg = self.call("GET", f"/api/events/{eid}/ingredients")
        self.assertEqual(st, 200)
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["五花肉"]["qty_text"], "1 kg")
        self.assertEqual(items["青椒"]["qty_text"], "3 个")
        self.assertEqual(agg["stats"]["dishes"], 2)

        # 采购勾选持久化
        st, d = self.call("POST", f"/api/events/{eid}/shopping/toggle",
                          {"key": "五花肉", "checked": True})
        self.assertEqual(st, 200)
        self.assertEqual(d["stats"]["checked"], 1)
        st, d = self.call("GET", f"/api/events/{eid}/shopping")
        chk = {it["key"]: it["checked"] for it in d["items"]}
        self.assertTrue(chk["五花肉"])
        self.assertFalse(chk["盐"])

        # 导出文本
        st, text = self.call("GET", f"/api/events/{eid}/shopping/export", raw=True)
        self.assertEqual(st, 200)
        self.assertIn("家宴采购清单 · 年夜饭", text)
        self.assertIn("☑ 五花肉 1 kg", text)
        self.assertIn("【肉蛋】", text)

        # 清空勾选
        st, d = self.call("POST", f"/api/events/{eid}/shopping/reset", {})
        self.assertEqual(d["stats"]["checked"], 0)

    def test_4_validation(self):
        st, d = self.call("POST", "/api/recipes", {"name": "", "ingredients": []})
        self.assertEqual(st, 400)
        st, d = self.call("POST", "/api/recipes", {"name": "空食材", "ingredients": []})
        self.assertEqual(st, 400)
        st, d = self.call("POST", "/api/recipes", {"name": "新菜", "ingredients": ["1个鸡蛋"]})
        self.assertEqual(st, 403)
        st, d = self.call("POST", "/api/events/99999/shopping/toggle", {"key": "x", "checked": True})
        self.assertEqual(st, 403)
        st, d = self.call("GET", "/api/recipes/999999")
        self.assertEqual(st, 404)
        st, d = self.call("GET", "/api/nope")
        self.assertEqual(st, 404)

    def test_5_enriched_detail_edit_and_static_img(self):
        # 1) 导入一条图文详情记录
        enr = os.path.join(TMP, "enriched.jsonl")
        rec = {
            "id": "900001", "name": "图文红烧肉", "desc": "带图的红烧肉做法",
            "author": "测试作者", "author_avatar": "/img/xcf/900001/author.webp",
            "cover": "/img/xcf/900001/cover.webp",
            "ingredients": ["500克五花肉", "2个鸡蛋"],
            "ingredients_detail": [{"name": "五花肉", "amount": "500克"},
                                   {"name": "鸡蛋", "amount": "2个"}],
            "steps": ["肉切块焯水", "小火炖 60 分钟"],
            "step_images": ["/img/xcf/900001/step1.webp", ""],
            "tips": "小火慢炖更入味", "score": "8.9",
            "stats": {"cooked": "100", "dishes": "120", "collects": "20", "pv": "3万"},
            "difficulty": "简单", "duration": "30分钟", "published_at": "2026-01-01",
            "categories": ["家常菜"], "labels": ["No.9 | 荣誉殿堂"],
            "url": "https://www.xiachufang.com/recipe/900001/",
        }
        with open(enr, "w", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        conn = J.connect()
        self.assertEqual(J.import_enriched(conn, enr), 1)
        self.assertEqual(J.import_enriched(conn, enr), 0)  # 幂等
        conn.close()

        # 2) 搜索命中图文菜谱，结果带 image / rating / enriched
        st, r = self.call("GET", "/api/recipes/search?q=" + urllib.parse.quote("图文红烧肉"))
        hit = next(x for x in r["results"] if x["name"] == "图文红烧肉")
        self.assertTrue(hit["enriched"])
        self.assertEqual(hit["image"], "/img/xcf/900001/cover.webp")
        self.assertEqual(hit["rating"], "8.9")
        rid = hit["id"]

        # 3) 详情包含图片/步骤图/小贴士/评分/原帖
        st, det = self.call("GET", f"/api/recipes/{rid}")
        self.assertEqual(det["detail"]["tips"], "小火慢炖更入味")
        self.assertEqual(det["detail"]["url"], "https://www.xiachufang.com/recipe/900001/")
        self.assertEqual(det["detail"]["step_images"][0], "/img/xcf/900001/step1.webp")
        self.assertEqual(det["detail"]["rating"], "8.9")

        # 4) 编辑后加入家宴：生成自家版本（local），保留来源、图片，修改后的食材生效
        st, state = self.call("POST", "/api/events",
                              {"name": "图文宴", "date": "2026-12-28", "nickname": "阿明"})
        eid = state["event"]["id"]
        st, d = self.call("POST", "/api/recipes", {
            "event_id": eid, "name": "我家少油红烧肉", "author": "小王", "servings": 1,
            "ingredients": ["300克五花肉", "3个鸡蛋", "适量冰糖"],
            "steps": ["五花肉切块", "少油煸炒后炖 40 分钟"],
            "from_recipe_id": rid})
        self.assertEqual(st, 200)
        new_rid = d["recipe_id"]
        self.assertNotEqual(new_rid, rid)
        dish = next(x for x in d["dishes"] if x["recipe_id"] == new_rid)
        self.assertEqual(dish["name"], "我家少油红烧肉")
        self.assertEqual(dish["ingredients"], ["300克五花肉", "3个鸡蛋", "适量冰糖"])
        st, det2 = self.call("GET", f"/api/recipes/{new_rid}")
        self.assertEqual(det2["source"], "local")
        self.assertEqual(det2["image"], "/img/xcf/900001/cover.webp")
        self.assertEqual(det2["adapted_from"], rid)
        # 未编辑字段原封不动：描述/作者/小贴士/步骤图/评分/原帖/头像/分类
        self.assertEqual(det2["description"], "带图的红烧肉做法")
        self.assertEqual(det2["author"], "测试作者")
        self.assertEqual(det2["detail"]["tips"], "小火慢炖更入味")
        self.assertEqual(det2["detail"]["step_images"][0], "/img/xcf/900001/step1.webp")
        self.assertEqual(det2["detail"]["rating"], "8.9")
        self.assertEqual(det2["detail"]["url"], "https://www.xiachufang.com/recipe/900001/")
        self.assertEqual(det2["detail"]["author_avatar"], "/img/xcf/900001/author.webp")
        self.assertEqual(det2["detail"]["categories"], ["家常菜"])
        self.assertEqual(det2["detail"]["source_name"], "图文红烧肉")
        # 改过的食材按新内容展示
        ings2 = {x["name"]: x["amount"] for x in det2["detail"]["ingredients_detail"]}
        self.assertEqual(ings2, {"五花肉": "300g", "鸡蛋": "3个", "冰糖": "适量"})
        # 只改菜名、不动食材和步骤：原 ingredients_detail / step_images 原样保留
        st, d2 = self.call("POST", "/api/recipes", {
            "event_id": eid, "name": "改个名红烧肉", "author": "小王", "servings": 1,
            "ingredients": ["500克五花肉", "2个鸡蛋"],
            "steps": ["肉切块焯水", "小火炖 60 分钟"],
            "from_recipe_id": rid})
        self.assertEqual(st, 200)
        st, det3 = self.call("GET", f"/api/recipes/{d2['recipe_id']}")
        self.assertEqual(det3["detail"]["ingredients_detail"],
                         [{"name": "五花肉", "amount": "500克"}, {"name": "鸡蛋", "amount": "2个"}])
        self.assertEqual(det3["detail"]["step_images"], ["/img/xcf/900001/step1.webp", ""])
        self.assertEqual(det3["detail"]["tips"], "小火慢炖更入味")
        st, agg = self.call("GET", f"/api/events/{eid}/ingredients")
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["五花肉"]["qty_text"], "800 g")
        self.assertEqual(items["鸡蛋"]["qty_text"], "5 个")

        # 5) 图片静态服务 + 路径穿越拦截
        imgdir = tempfile.mkdtemp(prefix="jiayan-img-")
        os.makedirs(os.path.join(imgdir, "xcf", "900001"))
        with open(os.path.join(imgdir, "xcf", "900001", "cover.webp"), "wb") as f:
            f.write(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
        old = J.STATIC_IMG_DIR
        J.STATIC_IMG_DIR = imgdir
        try:
            st, _, _ = self.raw_call("GET", "/img/xcf/900001/cover.webp", raw=True, uid=self.uid)
            self.assertEqual(st, 200)
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/img/xcf/900001/cover.webp")
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.headers.get("Content-Type"), "image/webp")
                self.assertTrue(resp.read().startswith(b"RIFF"))
            st, d = self.call("GET", "/img/xcf/900001/nope.webp")
            self.assertEqual(st, 404)
            st, d = self.call("GET", "/img/%2e%2e/%2e%2e/server.py")
            self.assertEqual(st, 404)
        finally:
            J.STATIC_IMG_DIR = old

    def test_6_fresh_catalog_migration_and_app_search(self):
        d = tempfile.mkdtemp(prefix="jiayan-fresh-")

        def rec(i, name, author, score, cooked):
            return {"id": i, "name": name, "desc": name + " 描述", "author": author,
                    "author_avatar": "", "cover": f"/img/xcf/{i}/cover.webp",
                    "ingredients": ["500克五花肉", "2个鸡蛋"],
                    "ingredients_detail": [{"name": "五花肉", "amount": "500克"},
                                           {"name": "鸡蛋", "amount": "2个"}],
                    "steps": ["切块", "炖 40 分钟"], "step_images": ["", ""], "tips": "",
                    "score": score, "stats": {"cooked": cooked}, "difficulty": "",
                    "duration": "", "published_at": "2026-01-01", "categories": ["家常菜"],
                    "labels": [], "url": f"https://www.xiachufang.com/recipe/{i}/"}

        details_path = os.path.join(d, "details.jsonl")
        with open(details_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(rec("900001", "图文红烧肉", "作者A", "8.9", "100"),
                               ensure_ascii=False) + "\n")
            f.write(json.dumps(rec("900002", "新版可乐鸡翅", "作者B", "9.1", "200"),
                               ensure_ascii=False) + "\n")
        catalog_path = os.path.join(d, "catalog.txt")
        with open(catalog_path, "w", encoding="utf-8") as f:
            f.write("900001\n900002\n")
        appsearch_path = os.path.join(d, "appsearch.jsonl")
        with open(appsearch_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"q": "可乐鸡翅", "ids": ["900002", "900099"]},
                               ensure_ascii=False) + "\n")
            f.write(json.dumps({"q": "红烧肉", "ids": ["900001"]}, ensure_ascii=False) + "\n")

        conn = J.connect()
        old = conn.execute("SELECT id FROM recipes WHERE xcf_id='900001'").fetchone()
        self.assertIsNotNone(old)
        st, state = self.call("GET", "/api/state")
        eid = state["event"]["id"]
        st, _ = self.call("POST", f"/api/events/{eid}/dishes",
                          {"recipe_id": old["id"], "servings": 2, "added_by": "测试"})
        self.assertEqual(st, 200)

        n = J.import_fresh_catalog(conn, appsearch_path=appsearch_path, catalog_path=catalog_path,
                                   details_path=details_path, force=True)
        self.assertEqual(n, 2)
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) c FROM recipes WHERE source='xcf'").fetchone()["c"], 2)
        new_row = conn.execute("SELECT id FROM recipes WHERE xcf_id='900001'").fetchone()
        self.assertNotEqual(new_row["id"], old["id"])
        loc = conn.execute(
            "SELECT * FROM recipes WHERE source='local' AND name='我家少油红烧肉'").fetchone()
        self.assertEqual(loc["adapted_from"], new_row["id"])
        dish = conn.execute("SELECT * FROM event_dishes WHERE event_id=? AND recipe_id=?",
                            (eid, new_row["id"])).fetchone()
        self.assertIsNotNone(dish)
        self.assertEqual(dish["servings"], 2)

        res = J.search_recipes(conn, "可乐鸡翅", 20)
        self.assertEqual([r["name"] for r in res], ["新版可乐鸡翅"])
        res2 = J.search_recipes(conn, "可乐鸡翅的做法", 20)
        self.assertEqual([r["name"] for r in res2], ["新版可乐鸡翅"])
        res3 = J.search_recipes(conn, "五花肉", 20)
        self.assertGreaterEqual(len(res3), 2)
        # 检索容错：app_search 词近似（差 1-2 字）也能命中
        id_900002 = conn.execute(
            "SELECT id FROM recipes WHERE xcf_id='900002'").fetchone()["id"]
        conn.execute("INSERT OR REPLACE INTO app_search(q, ids) VALUES(?, ?)",
                     ("西红柿炒鸡蛋", json.dumps([id_900002])))
        conn.commit()
        J._invalidate_cache()
        res4 = J.search_recipes(conn, "西红柿炒蛋", 20)
        self.assertEqual([r["name"] for r in res4], ["新版可乐鸡翅"])
        # 本地全文容错：缺字/多字也能按二字片段命中（图文烧肉 → 图文红烧肉）
        res5 = J.search_recipes(conn, "图文烧肉", 20)
        self.assertTrue(any(r["name"] == "图文红烧肉" for r in res5), res5)
        st, h = self.call("GET", "/healthz")
        self.assertEqual(h["app_search_queries"], 3)
        self.assertEqual(J.import_fresh_catalog(conn, appsearch_path=appsearch_path,
                                                catalog_path=catalog_path,
                                                details_path=details_path), 0)
        # 卡片型（无详情）目录：带 heat、card_only 标记、按热度排在浏览页前面
        rank_path = os.path.join(d, "rank.jsonl")
        with open(rank_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": "900003", "name": "热门卡片菜", "author": "作者C",
                                "score": "9.5", "cooked": "2.5万", "dishes": "30000",
                                "ings": ["鸡蛋", "番茄"], "desc": "只有卡片",
                                "cover_ident": "", "has_cover": False},
                               ensure_ascii=False) + "\n")
        n2 = J.import_fresh_catalog(conn, appsearch_path=appsearch_path,
                                    catalog_path=catalog_path, details_path=details_path,
                                    rank_path=rank_path, force=True)
        self.assertEqual(n2, 3)
        row = conn.execute("SELECT * FROM recipes WHERE xcf_id='900003'").fetchone()
        self.assertAlmostEqual(row["heat"], 25000.0)
        det3 = J._detail_public(row["detail_json"])
        self.assertTrue(det3["card_only"])
        self.assertEqual(row["steps"], "[]")
        st, b = self.call("GET", "/api/recipes/search?q=&page=1&page_size=1")
        self.assertEqual(b["results"][0]["name"], "热门卡片菜")  # 热度 2.5 万排第一
        conn.close()

    def test_7_isolation_invite_and_nickname(self):
        # B 新访客：无 cookie → 自动发 uid，看不到 A 的任何家宴
        st, d, uid_b = self.raw_call("GET", "/api/state", uid=None)
        self.assertEqual(st, 200)
        self.assertIsNone(d["event"])
        self.assertEqual(d["events"], [])
        self.assertTrue(uid_b and len(uid_b) == 32)
        # 创建家宴必须带昵称
        st, err, _ = self.raw_call("POST", "/api/events", {"name": "野外宴"}, uid=uid_b)
        self.assertEqual(st, 400)
        self.assertIn("昵称", err["error"])
        # B 无权访问 A 的家宴
        st, st_a = self.call("GET", "/api/state")
        eid_a = st_a["event"]["id"]
        for path in (f"/api/events/{eid_a}/ingredients", f"/api/events/{eid_a}/shopping",
                     f"/api/events/{eid_a}/shopping/export"):
            st, _, _ = self.raw_call("GET", path, uid=uid_b)
            self.assertEqual(st, 403, path)
        st, _, _ = self.raw_call("POST", f"/api/events/{eid_a}/dishes",
                                 {"recipe_id": 1, "servings": 1}, uid=uid_b)
        self.assertEqual(st, 403)
        st, _, _ = self.raw_call("POST", "/api/recipes",
                                 {"event_id": eid_a, "name": "x", "ingredients": ["500克五花肉"]},
                                 uid=uid_b)
        self.assertEqual(st, 403)
        # 家宴列表看不到 A 的家宴
        st, st_b, _ = self.raw_call("GET", "/api/state", uid=uid_b)
        self.assertIsNone(st_b["event"])
        self.assertEqual(st_b["events"], [])
        # 家宴里改编的食谱只在当前家宴菜单，不进全局食谱库（提交者自己也搜不到）
        st, sr_b, _ = self.raw_call(
            "GET", "/api/recipes/search?q=" + urllib.parse.quote("我家少油红烧肉"), uid=uid_b)
        self.assertNotIn("我家少油红烧肉", [x["name"] for x in sr_b["results"]])
        st, sr_a = self.call(
            "GET", "/api/recipes/search?q=" + urllib.parse.quote("我家少油红烧肉"))
        self.assertNotIn("我家少油红烧肉", [x["name"] for x in sr_a["results"]])
        # 但家宴成员仍可点开详情；其他家宴以外的人访问 404
        loc = next(x for x in st_a["dishes"] if x["source"] == "local")
        st, _, _ = self.raw_call("GET", f"/api/recipes/{loc['recipe_id']}", uid=uid_b)
        self.assertEqual(st, 404)
        st, _, _ = self.raw_call("GET", f"/api/recipes/{loc['recipe_id']}", uid=self.uid)
        self.assertEqual(st, 200)
        # A 创建私密家宴 → 得到邀请 token；B 通过链接加入（要昵称）
        st, created = self.call("POST", "/api/events",
                                {"name": "私密家宴", "date": "2027-01-01", "nickname": "A主人"})
        eid_new = created["event"]["id"]
        self.assertEqual(created["event"]["role"], "owner")
        token = created["event"]["invite_token"]
        self.assertTrue(token)
        st, info, _ = self.raw_call("GET", f"/api/invite/{token}", uid=None)
        self.assertEqual(st, 200)
        self.assertEqual(info["event_name"], "私密家宴")
        st, _, _ = self.raw_call("POST", "/api/join", {"token": token, "nickname": ""}, uid=uid_b)
        self.assertEqual(st, 400)
        st, joined, _ = self.raw_call("POST", "/api/join",
                                      {"token": token, "nickname": "B家人"}, uid=uid_b)
        self.assertEqual(st, 200)
        self.assertEqual(joined["event"]["id"], eid_new)
        self.assertEqual(joined["event"]["role"], "member")
        self.assertEqual([x["id"] for x in joined["events"]], [eid_new])
        self.assertEqual(joined["event"]["invite_token"], "")
        # 加入后可访问家宴，可以用成员昵称加菜
        st, _, _ = self.raw_call("GET", f"/api/events/{eid_new}/shopping", uid=uid_b)
        self.assertEqual(st, 200)
        conn = J.connect()
        cat = conn.execute(
            "SELECT id FROM recipes WHERE source='xcf' AND detail_json IS NOT NULL LIMIT 1").fetchone()
        conn.close()
        st, added, _ = self.raw_call("POST", f"/api/events/{eid_new}/dishes",
                                     {"recipe_id": cat["id"], "servings": 1}, uid=uid_b)
        self.assertEqual(st, 200)
        self.assertEqual(added["dishes"][0]["added_by"], "B家人")
        # 已加入的成员/创建人再次点邀请链接加入（改昵称）不应报错、角色不变
        st, rejoined, _ = self.raw_call("POST", "/api/join",
                                        {"token": token, "nickname": "A主人"}, uid=self.uid)
        self.assertEqual(st, 200, rejoined)
        self.assertEqual(rejoined["event"]["role"], "owner")
        self.assertEqual(rejoined["event"]["nickname"], "A主人")
        st, rejoined_b, _ = self.raw_call("POST", "/api/join",
                                          {"token": token, "nickname": "B家人"}, uid=uid_b)
        self.assertEqual(st, 200)
        self.assertEqual(rejoined_b["event"]["role"], "member")
        # 成员不能重置邀请链接；owner 可以，旧链接失效
        st, _, _ = self.raw_call("POST", f"/api/events/{eid_new}/invite/rotate", {}, uid=uid_b)
        self.assertEqual(st, 403)
        st, rot = self.call("POST", f"/api/events/{eid_new}/invite/rotate", {})
        new_token = rot["event"]["invite_token"]
        self.assertNotEqual(new_token, token)
        st, _, _ = self.raw_call("POST", "/api/join", {"token": token, "nickname": "丙"},
                                 uid="c" * 32)
        self.assertEqual(st, 404)
        st, d3, _ = self.raw_call("POST", "/api/join",
                                  {"token": new_token, "nickname": "丙"}, uid="c" * 32)
        self.assertEqual(st, 200)
        self.assertEqual(d3["event"]["id"], eid_new)
        self.assertEqual(d3["event"]["role"], "member")


    def test_8_admin_backend_visitors_events_recipes_audit(self):
        def admin_call(method, path, body=None, cookie=None):
            url = f"http://127.0.0.1:{self.port}{path}"
            data = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"}
            if cookie:
                headers["Cookie"] = "jy_admin=" + cookie
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req) as r:
                    sc = r.headers.get_all("Set-Cookie") or []
                    tok = None
                    for c in sc:
                        m = re.search(r"jy_admin=([A-Za-z0-9_-]{16,64})", c)
                        if m:
                            tok = m.group(1)
                    return r.status, json.loads(r.read()), tok
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read()), None

        # 未登录访问管理接口 → 401
        st, _, _ = admin_call("GET", "/api/admin/overview")
        self.assertEqual(st, 401)
        # 密码错 → 401；正确 → 200 + cookie
        st, _, tok = admin_call("POST", "/api/admin/login",
                                {"username": "admin", "password": "wrong"})
        self.assertEqual(st, 401)
        st, d, tok = admin_call("POST", "/api/admin/login",
                                {"username": "admin", "password": "demo123"})
        self.assertEqual(st, 200)
        self.assertTrue(tok)
        # 概览
        st, ov, _ = admin_call("GET", "/api/admin/overview", cookie=tok)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(ov["visitors"], 1)
        self.assertGreaterEqual(ov["events"], 2)
        self.assertGreaterEqual(ov["local_recipes"], 2)
        self.assertGreaterEqual(ov["audit"], 5)
        # 访客列表 + 单个访客详情（A 的 uid）
        st, vs, _ = admin_call("GET", "/api/admin/visitors", cookie=tok)
        self.assertEqual(st, 200)
        item = next(x for x in vs["items"] if x["uid"] == self.uid)
        self.assertGreaterEqual(item["owned"], 2)
        self.assertGreaterEqual(item["recipes_cnt"], 2)
        st, vd, _ = admin_call("GET", f"/api/admin/visitors/{self.uid}", cookie=tok)
        self.assertEqual(st, 200)
        names = [m["name"] for m in vd["memberships"]]
        self.assertIn("私密家宴", names)
        self.assertTrue(any(r["name"] == "我家少油红烧肉" for r in vd["recipes"]))
        acts = [a["action"] for a in vd["audit"]]
        self.assertIn("event_create", acts)
        self.assertIn("dish_add", acts)
        # 家宴列表 + 家宴详情（成员/菜单/投稿/审计）
        st, evs, _ = admin_call("GET", "/api/admin/events", cookie=tok)
        self.assertEqual(st, 200)
        ev = next(x for x in evs["items"] if x["name"] == "私密家宴")
        self.assertGreaterEqual(ev["members"], 3)  # A主人 + B家人 + 丙
        st, ed, _ = admin_call("GET", f"/api/admin/events/{ev['id']}", cookie=tok)
        self.assertEqual(st, 200)
        roles = {m["nickname"]: m["role"] for m in ed["members"]}
        self.assertEqual(roles.get("A主人"), "owner")
        self.assertEqual(roles.get("B家人"), "member")
        self.assertTrue(any(x["added_by"] == "B家人" for x in ed["dishes"]))
        self.assertTrue(any(a["action"] == "dish_add" for a in ed["audit"]))
        # 投稿菜谱列表
        st, rc, _ = admin_call("GET", "/api/admin/recipes", cookie=tok)
        self.assertEqual(st, 200)
        r = next(x for x in rc["items"] if x["name"] == "我家少油红烧肉")
        self.assertTrue(r["event_name"])
        self.assertIn("300克五花肉", r["ingredients"])
        # 操作记录筛选
        st, au, _ = admin_call("GET", "/api/admin/audit?action=event_join", cookie=tok)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(au["count"], 2)
        self.assertTrue(all(x["action"] == "event_join" for x in au["items"]))
        st, au2, _ = admin_call("GET", "/api/admin/audit?uid=" + self.uid, cookie=tok)
        self.assertTrue(any(x["action"] == "event_create" for x in au2["items"]))
        # 页面本身可访问
        st, html = self.call("GET", "/admin", raw=True)
        self.assertEqual(st, 200)
        self.assertIn("管理后台", html)
        # 退出 → 会话失效
        st, _, _ = admin_call("POST", "/api/admin/logout", {}, cookie=tok)
        self.assertEqual(st, 200)
        st, _, _ = admin_call("GET", "/api/admin/overview", cookie=tok)
        self.assertEqual(st, 401)


    def test_9_search_pagination_ranked_full(self):
        # 补一条下厨房原谱，保证「红烧肉」有 App 结果 + 本地目录兜底两条
        self._insert_recipe("家常红烧肉", ["500克五花肉"], ["炖"], source="xcf", heat=10)
        # 没搜索词：直接分页浏览全量目录
        st, b1 = self.call("GET", "/api/recipes/search?q=&page=1&page_size=1")
        self.assertEqual(st, 200)
        total_b = b1["total"]
        self.assertGreaterEqual(total_b, 2)
        self.assertEqual(len(b1["results"]), 1)
        self.assertTrue(b1["has_more"])
        self.assertEqual(b1["results"][0]["rank"], 1)
        st, b2 = self.call("GET", "/api/recipes/search?q=&page=2&page_size=1")
        self.assertEqual(b2["total"], total_b)
        self.assertEqual(b2["results"][0]["rank"], 2)
        self.assertNotEqual(b2["results"][0]["id"], b1["results"][0]["id"])
        st, blast = self.call("GET", f"/api/recipes/search?q=&page={total_b}&page_size=1")
        self.assertEqual(len(blast["results"]), 1)
        self.assertFalse(blast["has_more"])
        st, b0 = self.call("GET", f"/api/recipes/search?q=&page={total_b + 1}&page_size=1")
        self.assertEqual(b0["results"], [])
        self.assertEqual(b0["total"], total_b)
        q = urllib.parse.quote("红烧肉")
        st, d = self.call("GET", f"/api/recipes/search?q={q}&page=1&page_size=1")
        self.assertEqual(st, 200)
        self.assertGreaterEqual(d["total"], 2)
        self.assertEqual(len(d["results"]), 1)
        self.assertEqual(d["page"], 1)
        self.assertEqual(d["page_size"], 1)
        self.assertTrue(d["has_more"])
        first = d["results"][0]
        self.assertEqual(first["rank"], 1)
        self.assertEqual(first["app_rank"], 1)
        self.assertEqual(first["name"], "图文红烧肉")  # App 快照排名在前
        st, d2 = self.call("GET", f"/api/recipes/search?q={q}&page=2&page_size=1")
        self.assertEqual(d2["page"], 2)
        self.assertEqual(d2["results"][0]["rank"], 2)
        self.assertNotEqual(d2["results"][0]["id"], first["id"])
        self.assertNotIn("app_rank", d2["results"][0])
        total = d["total"]
        st, dl = self.call("GET", f"/api/recipes/search?q={q}&page={total}&page_size=1")
        self.assertEqual(len(dl["results"]), 1)
        self.assertFalse(dl["has_more"])
        # 超范围页：空结果但 total 不变
        st, dx = self.call("GET", f"/api/recipes/search?q={q}&page={total + 5}&page_size=1")
        self.assertEqual(dx["results"], [])
        self.assertEqual(dx["total"], total)
        # 兼容 limit 参数当作 page_size；后缀归一也支持分页
        st, d3 = self.call("GET", f"/api/recipes/search?q={q}%E7%9A%84%E5%81%9A%E6%B3%95&limit=1")
        self.assertEqual(st, 200)
        self.assertEqual(len(d3["results"]), 1)
        self.assertEqual(d3["page_size"], 1)

    def test_10_concurrent_writes_20_threads_no_locked(self):
        import concurrent.futures
        n = 24
        barrier = threading.Barrier(n)

        def worker(i):
            barrier.wait()
            st, data, _uid = self.raw_call(
                "POST", "/api/events",
                {"name": f"并发宴{i}", "date": "2026-12-31", "nickname": f"并发{i}"},
                uid=None)
            return st, data

        with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
            results = list(pool.map(worker, range(n)))

        locked = [r for r in results
                  if "locked" in json.dumps(r[1], ensure_ascii=False).lower()]
        self.assertEqual(locked, [])
        self.assertEqual([st for st, _ in results], [200] * n)
        conn = J.connect()
        try:
            cnt = conn.execute(
                "SELECT COUNT(*) c FROM events WHERE name LIKE '并发宴%'").fetchone()["c"]
            self.assertEqual(cnt, n)
            bt = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            self.assertGreaterEqual(bt, 30000)
        finally:
            conn.close()

    def test_11_auth_register_login_recover_on_new_device(self):
        # 1) 旧访客（无密码）建家宴
        st, ev, uid_old = self.raw_call(
            "POST", "/api/events",
            {"name": "找回测试宴", "date": "2026-12-31", "nickname": "认证测试"},
            uid=None)
        self.assertEqual(st, 200)
        st, chk, _ = self.raw_call(
            "GET", "/api/auth/check?nickname=" + urllib.parse.quote("认证测试"), uid=None)
        self.assertEqual(st, 200)
        self.assertTrue(chk["exists"])
        self.assertFalse(chk["can_login"])
        self.assertTrue(chk["needs_setup"])
        # 2) 换设备（新 uid）走注册（首次设密码）→ 绑定回旧 uid，找回原家宴
        st, some, _ = self.raw_call(
            "GET", "/api/state", uid="d" * 32)
        self.assertEqual(st, 200)
        st, reg, uid_new = self.raw_call(
            "POST", "/api/auth/register",
            {"nickname": "认证测试", "password": "pass1234", "confirm": "pass1234"},
            uid="d" * 32)
        self.assertEqual(st, 200)
        self.assertEqual(reg["uid"], uid_old)
        self.assertEqual(uid_new, uid_old)
        self.assertTrue(reg["claimed_legacy"])
        st, state, _ = self.raw_call("GET", "/api/state", uid=uid_new)
        self.assertEqual(st, 200)
        self.assertTrue(state["me"]["logged_in"])
        self.assertEqual(state["event"]["name"], "找回测试宴")
        # 3) 又一台新设备：密码错误 401，正确密码登录成功并拿回同一 uid/家宴
        st, login, _ = self.raw_call(
            "POST", "/api/auth/login",
            {"nickname": "认证测试", "password": "wrong"}, uid=None)
        self.assertEqual(st, 401)
        self.assertEqual(login["code"], "bad_password")
        st, login, uid_login = self.raw_call(
            "POST", "/api/auth/login",
            {"nickname": "认证测试", "password": "pass1234"}, uid=None)
        self.assertEqual(st, 200)
        self.assertEqual(uid_login, uid_old)
        st, state, _ = self.raw_call("GET", "/api/state", uid=uid_login)
        self.assertEqual(state["event"]["name"], "找回测试宴")
        # check 现在可以正常登录
        st, chk, _ = self.raw_call(
            "GET", "/api/auth/check?nickname=" + urllib.parse.quote("认证测试"), uid=None)
        self.assertTrue(chk["can_login"])
        self.assertFalse(chk["needs_setup"])
        # 4) 全新昵称：check 提示不存在；两次密码不一致 400；注册后换设备可登录
        st, chk, _ = self.raw_call(
            "GET", "/api/auth/check?nickname=" + urllib.parse.quote("全新昵称X"), uid=None)
        self.assertFalse(chk["exists"])
        self.assertFalse(chk["can_login"])
        self.assertFalse(chk["needs_setup"])
        st, err, _ = self.raw_call(
            "POST", "/api/auth/register",
            {"nickname": "全新昵称X", "password": "abcd1234", "confirm": "abcd9999"},
            uid=None)
        self.assertEqual(st, 400)
        self.assertIn("不一致", err["error"])
        st, reg2, uid_x = self.raw_call(
            "POST", "/api/auth/register",
            {"nickname": "全新昵称X", "password": "abcd1234", "confirm": "abcd1234"},
            uid=None)
        self.assertEqual(st, 200)
        self.assertFalse(reg2["claimed_legacy"])
        self.assertTrue(uid_x and len(uid_x) == 32)
        # 重复注册同昵称 → 409 exists
        st, dup, _ = self.raw_call(
            "POST", "/api/auth/register",
            {"nickname": "全新昵称X", "password": "abcd1234", "confirm": "abcd1234"},
            uid=None)
        self.assertEqual(st, 409)
        self.assertEqual(dup["code"], "exists")
        st, login2, uid_x2 = self.raw_call(
            "POST", "/api/auth/login",
            {"nickname": "全新昵称X", "password": "abcd1234"}, uid=None)
        self.assertEqual(st, 200)
        self.assertEqual(uid_x2, uid_x)
        # 5) 退出登录：清 cookie
        st, out, _ = self.raw_call("POST", "/api/auth/logout", {}, uid=uid_x)
        self.assertEqual(st, 200)
        self.assertFalse(out["logged_in"])
        # 6) 密码不明文入库
        conn = J.connect()
        try:
            row = conn.execute("SELECT * FROM accounts WHERE uid=?", (uid_x,)).fetchone()
            self.assertNotEqual(row["pwd_hash"], "abcd1234")
            self.assertNotIn("abcd1234", row["pwd_hash"])
        finally:
            conn.close()

    def test_12_logout_keepalive_body_consumed(self):
        # 回归：POST /api/auth/logout 带 body {} 后，同一 keep-alive 连接必须还能正常 GET
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            body = json.dumps({})
            c.request("POST", "/api/auth/logout", body=body,
                      headers={"Content-Type": "application/json",
                               "Content-Length": str(len(body))})
            r = c.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
            self.assertIn("jy_uid=;", r.getheader("Set-Cookie") or "")
            c.request("GET", "/healthz")
            r2 = c.getresponse()
            data2 = r2.read()
            self.assertEqual(r2.status, 200, data2[:120])
            self.assertTrue(json.loads(data2)["ok"])
        finally:
            c.close()
        # POST /api/admin/logout 同理（浏览器管理后台退出）
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            body = json.dumps({})
            c.request("POST", "/api/admin/logout", body=body,
                      headers={"Content-Type": "application/json",
                               "Content-Length": str(len(body))})
            r = c.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
            c.request("GET", "/healthz")
            r2 = c.getresponse()
            self.assertEqual(r2.status, 200)
            r2.read()
        finally:
            c.close()

    def test_z2_edit_submitted_recipe_by_submitter_only(self):
        import base64
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lz1cAAAAAElFTkSuQmCC")
        imgdir = tempfile.mkdtemp(prefix="jiayan-up2-")
        old_img = J.STATIC_IMG_DIR
        J.STATIC_IMG_DIR = imgdir
        try:
            st, _, uid_a = self.raw_call("GET", "/api/state")
            self.assertEqual(st, 200)
            st, d, _ = self.raw_call("POST", "/api/events", {
                "name": "甲乙宴", "date": "2026-12-30", "nickname": "甲"}, uid=uid_a)
            self.assertEqual(st, 200)
            eid = d["event"]["id"]
            token = d["event"]["invite_token"]
            st, _, uid_b = self.raw_call("GET", "/api/state")
            st, d, _ = self.raw_call("POST", "/api/join", {
                "token": token, "nickname": "乙"}, uid=uid_b)
            self.assertEqual(st, 200)
            # 甲从菜谱库选一道菜，改编后加入家宴（生成家宴内版本）
            src_id = self._insert_recipe("原版红烧肉", ["500克五花肉", "适量盐"],
                                         ["焯水", "炖"], source="xcf", author="甲")
            st, d, _ = self.raw_call("POST", "/api/recipes", {
                "event_id": eid, "name": "甲的红烧肉", "author": "甲", "servings": 1,
                "ingredients": ["500克五花肉", "适量盐"], "steps": ["焯水", "炖"],
                "from_recipe_id": src_id}, uid=uid_a)
            self.assertEqual(st, 200)
            rid = d["recipe_id"]
            self.assertTrue(next(x for x in d["dishes"] if x["recipe_id"] == rid)["can_edit"])
            # 改编版本不进入全局食谱库
            st, sr_loc, _ = self.raw_call(
                "GET", "/api/recipes/search?q=" + urllib.parse.quote("甲的红烧肉"), uid=uid_a)
            self.assertNotIn("甲的红烧肉", [x["name"] for x in sr_loc["results"]])
            # 乙（同家宴成员但不是提交者）看不到编辑入口、也改不了
            st, d, _ = self.raw_call("GET", f"/api/state?event_id={eid}", uid=uid_b)
            self.assertFalse(next(x for x in d["dishes"] if x["recipe_id"] == rid)["can_edit"])
            st, err, _ = self.raw_call("POST", f"/api/recipes/{rid}", {
                "event_id": eid, "name": "乙改的", "ingredients": ["500克五花肉"],
                "steps": ["x"]}, uid=uid_b)
            self.assertEqual(st, 403)
            # 甲上传封面并原地更新：菜名/食材/做法/份数/封面/描述/小贴士/步骤图
            data_url = "data:image/png;base64," + base64.b64encode(png).decode()
            st, up, _ = self.raw_call("POST", "/api/uploads", {"data_url": data_url}, uid=uid_a)
            self.assertEqual(st, 200)
            st, d, _ = self.raw_call("POST", f"/api/recipes/{rid}", {
                "event_id": eid, "name": "甲的红烧肉（改良）", "servings": 2,
                "ingredients": ["300克五花肉", "2个鸡蛋"], "steps": ["切块", "炖 40 分钟"],
                "description": "我家的做法", "tips": "少油更香", "image": up["url"],
                "step_images": [up["url"], ""]}, uid=uid_a)
            self.assertEqual(st, 200, d)
            self.assertEqual(d["recipe_id"], rid)
            dish = next(x for x in d["dishes"] if x["recipe_id"] == rid)
            self.assertEqual(dish["name"], "甲的红烧肉（改良）")
            self.assertEqual(dish["servings"], 2)
            self.assertTrue(dish["can_edit"])
            st, det, _ = self.raw_call("GET", f"/api/recipes/{rid}", uid=uid_a)
            self.assertEqual(det["name"], "甲的红烧肉（改良）")
            self.assertEqual(det["author"], "甲")
            self.assertEqual(det["image"], up["url"])
            self.assertEqual(det["description"], "我家的做法")
            self.assertEqual(det["detail"]["tips"], "少油更香")
            self.assertEqual(det["detail"]["step_images"], [up["url"], ""])
            self.assertEqual({x["name"] for x in det["detail"]["ingredients_detail"]},
                             {"五花肉", "鸡蛋"})
            # 汇总按新食材 ×2 份更新
            st, agg, _ = self.raw_call("GET", f"/api/events/{eid}/ingredients", uid=uid_a)
            items = {it["key"]: it for it in agg["items"]}
            self.assertEqual(items["五花肉"]["qty_text"], "600 g")
            self.assertEqual(items["鸡蛋"]["qty_text"], "4 个")
            # 再改菜名但不传富文本字段：封面/小贴士/步骤图/描述原样保留
            st, d, _ = self.raw_call("POST", f"/api/recipes/{rid}", {
                "event_id": eid, "name": "甲的红烧肉（终版）",
                "ingredients": ["300克五花肉", "2个鸡蛋"], "steps": ["切块", "炖 40 分钟"]},
                uid=uid_a)
            self.assertEqual(st, 200)
            st, det, _ = self.raw_call("GET", f"/api/recipes/{rid}", uid=uid_a)
            self.assertEqual(det["image"], up["url"])
            self.assertEqual(det["description"], "我家的做法")
            self.assertEqual(det["detail"]["tips"], "少油更香")
            self.assertEqual(det["detail"]["step_images"], [up["url"], ""])
            self.assertEqual(det["detail"]["ingredients_detail"][0]["amount"], "300g")
            # 下厨房原谱（source=xcf）不能被当本地食谱编辑
            st, sr, _ = self.raw_call("GET", "/api/recipes/search?q=" + urllib.parse.quote("红烧肉"), uid=uid_a)
            xcf_id = next(x["id"] for x in sr["results"] if x["source"] == "xcf")
            st, err, _ = self.raw_call("POST", f"/api/recipes/{xcf_id}", {
                "event_id": eid, "name": "改原谱", "ingredients": ["1个鸡蛋"], "steps": ["x"]},
                uid=uid_a)
            self.assertEqual(st, 403)
        finally:
            J.STATIC_IMG_DIR = old_img

    def test_z3_edit_direct_xcf_dish_creates_event_copy(self):
        st, _, uid_a = self.raw_call("GET", "/api/state")
        st, d, _ = self.raw_call("POST", "/api/events", {
            "name": "直加菜宴", "date": "2026-12-30", "nickname": "甲"}, uid=uid_a)
        self.assertEqual(st, 200)
        eid = d["event"]["id"]
        token = d["event"]["invite_token"]
        st, _, uid_b = self.raw_call("GET", "/api/state")
        st, _, _ = self.raw_call("POST", "/api/join", {
            "token": token, "nickname": "乙"}, uid=uid_b)
        self.assertEqual(st, 200)
        detail = {
            "id": "900003", "name": "对外原谱", "desc": "原简介", "author": "原作者",
            "author_avatar": "/img/xcf/900003/author.webp", "cover": "/img/xcf/900003/cover.webp",
            "ingredients": ["500克五花肉"],
            "ingredients_detail": [{"name": "五花肉", "amount": "500克"}],
            "steps": ["第一步", "第二步"],
            "step_images": ["/img/xcf/900003/s1.webp", "/img/xcf/900003/s2.webp"],
            "tips": "原小贴士", "score": "9.1", "stats": {"cooked": "88"},
            "categories": ["家常菜"], "labels": [],
            "url": "https://www.xiachufang.com/recipe/900003/",
        }
        xcf_id = self._insert_recipe(
            "对外原谱", ["500克五花肉"], ["第一步", "第二步"], source="xcf",
            detail=detail, author="原作者", desc="原简介",
            image="/img/xcf/900003/cover.webp", heat=88)
        st, d, _ = self.raw_call("POST", f"/api/events/{eid}/dishes", {
            "recipe_id": xcf_id, "servings": 1, "added_by": "甲"}, uid=uid_a)
        self.assertEqual(st, 200)
        dish_id = d["dishes"][0]["dish_id"]
        self.assertEqual(d["dishes"][0]["edit_mode"], "adapt")
        self.assertTrue(d["dishes"][0]["can_edit"])
        # 甲编辑直接加入的下厨房菜：保存为当前家宴的自家版本，替换菜单里这道菜
        st, d, _ = self.raw_call("POST", "/api/recipes", {
            "event_id": eid, "name": "我家原谱", "servings": 2,
            "ingredients": ["300克五花肉", "2个鸡蛋"],
            "steps": ["新步骤一", "新步骤二", "新步骤三"],
            "from_recipe_id": xcf_id, "replace_dish_id": dish_id,
            "description": "家宴版简介", "tips": "家宴版贴士",
            "step_images": ["/img/xcf/900003/s1.webp", "", "/img/xcf/900003/s2.webp"]},
            uid=uid_a)
        self.assertEqual(st, 200, d)
        new_rid = d["recipe_id"]
        self.assertNotEqual(new_rid, xcf_id)
        self.assertEqual(len(d["dishes"]), 1)
        dish = d["dishes"][0]
        self.assertEqual(dish["dish_id"], dish_id)
        self.assertEqual(dish["recipe_id"], new_rid)
        self.assertEqual(dish["name"], "我家原谱")
        self.assertEqual(dish["servings"], 2)
        self.assertEqual(dish["edit_mode"], "update")
        self.assertTrue(dish["can_edit"])
        # 原下厨房菜谱完全未被改动
        st, orig, _ = self.raw_call("GET", f"/api/recipes/{xcf_id}", uid=uid_a)
        self.assertEqual(orig["name"], "对外原谱")
        self.assertEqual(orig["description"], "原简介")
        self.assertEqual(orig["steps"], ["第一步", "第二步"])
        self.assertEqual(orig["detail"]["tips"], "原小贴士")
        self.assertEqual(orig["detail"]["step_images"],
                         ["/img/xcf/900003/s1.webp", "/img/xcf/900003/s2.webp"])
        # 改编版不进全局食谱库；原谱仍在库里且可被其他人搜到
        st, sres, _ = self.raw_call(
            "GET", "/api/recipes/search?q=" + urllib.parse.quote("我家原谱"), uid=uid_a)
        self.assertNotIn("我家原谱", [x["name"] for x in sres["results"]])
        st, sres2, _ = self.raw_call(
            "GET", "/api/recipes/search?q=" + urllib.parse.quote("对外原谱"), uid=uid_b)
        self.assertTrue(any(x["name"] == "对外原谱" and x["source"] == "xcf"
                            for x in sres2["results"]))
        # 家宴版本保留原谱未改字段（评分/作者/头像等）
        st, det, _ = self.raw_call("GET", f"/api/recipes/{new_rid}", uid=uid_a)
        self.assertEqual(det["detail"]["rating"], "9.1")
        self.assertEqual(det["author"], "原作者")
        self.assertEqual(det["description"], "家宴版简介")
        self.assertEqual(det["detail"]["tips"], "家宴版贴士")
        self.assertEqual(det["detail"]["author_avatar"], "/img/xcf/900003/author.webp")
        # 已变为甲的家宴版本：乙不能编辑/替换
        st, st_b, _ = self.raw_call("GET", f"/api/state?event_id={eid}", uid=uid_b)
        dish_b = next(x for x in st_b["dishes"] if x["dish_id"] == dish_id)
        self.assertFalse(dish_b["can_edit"])
        self.assertEqual(dish_b["edit_mode"], "")
        st, err, _ = self.raw_call("POST", "/api/recipes", {
            "event_id": eid, "name": "乙抢改", "ingredients": ["1个鸡蛋"],
            "steps": ["x"], "from_recipe_id": new_rid, "replace_dish_id": dish_id},
            uid=uid_b)
        self.assertEqual(st, 403)
        # 甲再改步骤（删中间一步）并对齐步骤图
        st, d, _ = self.raw_call("POST", f"/api/recipes/{new_rid}", {
            "event_id": eid, "name": "我家原谱",
            "ingredients": ["300克五花肉", "2个鸡蛋"],
            "steps": ["新步骤一", "新步骤三"],
            "step_images": ["/img/xcf/900003/s1.webp", "/img/xcf/900003/s2.webp"]},
            uid=uid_a)
        self.assertEqual(st, 200, d)
        st, det, _ = self.raw_call("GET", f"/api/recipes/{new_rid}", uid=uid_a)
        self.assertEqual(det["steps"], ["新步骤一", "新步骤三"])
        self.assertEqual(det["detail"]["step_images"],
                         ["/img/xcf/900003/s1.webp", "/img/xcf/900003/s2.webp"])
        # 只改某步文字、不动图片：step_images 原样保留
        st, d, _ = self.raw_call("POST", f"/api/recipes/{new_rid}", {
            "event_id": eid, "name": "我家原谱",
            "ingredients": ["300克五花肉", "2个鸡蛋"],
            "steps": ["改过的步骤一", "新步骤三"]}, uid=uid_a)
        self.assertEqual(st, 200)
        st, det, _ = self.raw_call("GET", f"/api/recipes/{new_rid}", uid=uid_a)
        self.assertEqual(det["detail"]["step_images"],
                         ["/img/xcf/900003/s1.webp", "/img/xcf/900003/s2.webp"])

    def test_z4_menu_reorder_drag(self):
        st, _, uid_a = self.raw_call("GET", "/api/state")
        st, d, _ = self.raw_call("POST", "/api/events", {
            "name": "排菜宴", "date": "2026-12-31", "nickname": "甲"}, uid=uid_a)
        self.assertEqual(st, 200)
        eid = d["event"]["id"]
        token = d["event"]["invite_token"]
        st, _, uid_b = self.raw_call("GET", "/api/state")
        st, _, _ = self.raw_call("POST", "/api/join", {
            "token": token, "nickname": "乙"}, uid=uid_b)
        self.assertEqual(st, 200)
        dish_ids = {}
        for nm in ("菜一", "菜二", "菜三"):
            rid = self._insert_recipe(nm, ["1个鸡蛋"], ["炒"], source="xcf")
            st, d, _ = self.raw_call("POST", f"/api/events/{eid}/dishes", {
                "recipe_id": rid, "servings": 1, "added_by": "甲"}, uid=uid_a)
            self.assertEqual(st, 200)
            dish_ids[nm] = next(x["dish_id"] for x in d["dishes"] if x["recipe_id"] == rid)
        st, st_a, _ = self.raw_call("GET", f"/api/state?event_id={eid}", uid=uid_a)
        self.assertEqual([x["name"] for x in st_a["dishes"]], ["菜一", "菜二", "菜三"])
        new_order = ["菜三", "菜一", "菜二"]
        st, d, _ = self.raw_call("POST", f"/api/events/{eid}/dishes/reorder", {
            "dish_ids": [dish_ids[nm] for nm in new_order]}, uid=uid_b)
        self.assertEqual(st, 200, d)
        self.assertEqual([x["name"] for x in d["dishes"]], new_order)
        self.assertEqual([x["sort_order"] for x in d["dishes"]], [1, 2, 3])
        # 顺序已落库
        st, st_a, _ = self.raw_call("GET", f"/api/state?event_id={eid}", uid=uid_a)
        self.assertEqual([x["name"] for x in st_a["dishes"]], new_order)
        # 非成员 / 缺菜 / 重复 dish_id 都拒绝
        st, _, uid_c = self.raw_call("GET", "/api/state")
        st, err, _ = self.raw_call("POST", f"/api/events/{eid}/dishes/reorder", {
            "dish_ids": [dish_ids[nm] for nm in new_order]}, uid=uid_c)
        self.assertEqual(st, 403)
        st, err, _ = self.raw_call("POST", f"/api/events/{eid}/dishes/reorder", {
            "dish_ids": [dish_ids["菜一"]]}, uid=uid_a)
        self.assertEqual(st, 400)
        st, err, _ = self.raw_call("POST", f"/api/events/{eid}/dishes/reorder", {
            "dish_ids": [dish_ids["菜一"], dish_ids["菜一"], dish_ids["菜二"]]}, uid=uid_a)
        self.assertEqual(st, 400)
        # 调整顺序后新加的菜追加到最后
        rid4 = self._insert_recipe("菜四", ["1个鸡蛋"], ["炒"], source="xcf")
        st, d, _ = self.raw_call("POST", f"/api/events/{eid}/dishes", {
            "recipe_id": rid4, "servings": 1, "added_by": "甲"}, uid=uid_a)
        self.assertEqual(st, 200)
        self.assertEqual([x["name"] for x in d["dishes"]], new_order + ["菜四"])

    def test_z_edit_cover_tips_desc_step_images_and_upload(self):
        import base64
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lz1cAAAAAElFTkSuQmCC")
        imgdir = tempfile.mkdtemp(prefix="jiayan-up-")
        old_img = J.STATIC_IMG_DIR
        J.STATIC_IMG_DIR = imgdir
        try:
            st, ev = self.call("POST", "/api/events",
                               {"name": "富文本宴", "date": "2026-12-30", "nickname": "阿图"})
            self.assertEqual(st, 200)
            eid = ev["event"]["id"]
            src = {
                "id": "900002", "name": "原版图文菜", "desc": "原描述", "author": "原作者",
                "author_avatar": "/img/xcf/900002/author.webp",
                "cover": "/img/xcf/900002/cover.webp",
                "ingredients": ["500克五花肉"], "steps": ["第一步", "第二步"],
                "ingredients_detail": [{"name": "五花肉", "amount": "500克"}],
                "step_images": ["/img/xcf/900002/s1.webp", "/img/xcf/900002/s2.webp"],
                "tips": "原小贴士", "score": "8.7", "stats": {"cooked": "50"},
                "categories": ["家常菜"], "labels": [], "url": "https://www.xiachufang.com/recipe/900002/",
            }
            conn = J.connect()
            cur = conn.execute(
                "INSERT INTO recipes(source,name,dish,description,author,ingredients,steps,"
                "search_blob,created_at,xcf_id,image,detail_json,heat)"
                " VALUES('xcf',?,?,?,?,?,?,?,?,?,?,?,?)",
                ("原版图文菜", "", "原描述", "原作者",
                 json.dumps(src["ingredients"], ensure_ascii=False),
                 json.dumps(src["steps"], ensure_ascii=False), "原版图文菜", "2026-12-30 00:00:00",
                 "900002", "/img/xcf/900002/cover.webp", json.dumps(src, ensure_ascii=False), 50))
            rid = cur.lastrowid
            J._rebuild_search_docs(conn)
            J._invalidate_cache()
            conn.close()
            # 上传图片（受限站内路径 + 真实落盘可访问）
            data_url = "data:image/png;base64," + base64.b64encode(png).decode()
            st, up = self.call("POST", "/api/uploads", {"data_url": data_url})
            self.assertEqual(st, 200)
            self.assertTrue(up["url"].startswith("/img/uploads/"))
            self.assertTrue(up["url"].endswith(".png"))
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{up['url']}") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "image/png")
                self.assertTrue(resp.read().startswith(b"\x89PNG"))
            new_img = up["url"]
            # 安全校验：外链 / javascript / 路径穿越一律拒绝
            for bad in ("https://evil/x.jpg", "javascript:alert(1)", "/img/../secret"):
                st, r = self.call("POST", "/api/recipes", {
                    "event_id": eid, "name": "坏图菜", "author": "阿图", "servings": 1,
                    "ingredients": ["1个鸡蛋"], "steps": ["炒"], "from_recipe_id": rid,
                    "image": bad})
                self.assertEqual(st, 400)
            # 非法步骤图同样拒绝
            st, r = self.call("POST", "/api/recipes", {
                "event_id": eid, "name": "坏步骤图", "author": "阿图", "servings": 1,
                "ingredients": ["1个鸡蛋"], "steps": ["炒"], "from_recipe_id": rid,
                "step_images": ["https://evil/x.jpg"]})
            self.assertEqual(st, 400)
            # 保存：改封面/小贴士/描述/步骤图文字，未改字段（评分/头像/原帖等）保留
            st, d = self.call("POST", "/api/recipes", {
                "event_id": eid, "name": "改过的图文菜", "author": "阿图", "servings": 1,
                "ingredients": ["500克五花肉"], "steps": ["第一步", "第二步"],
                "from_recipe_id": rid, "image": new_img,
                "description": "新描述", "tips": "新小贴士\n第二行",
                "step_images": [new_img, ""]})
            self.assertEqual(st, 200, d)
            st, det = self.call("GET", f"/api/recipes/{d['recipe_id']}")
            self.assertEqual(det["image"], new_img)
            self.assertEqual(det["description"], "新描述")
            self.assertEqual(det["detail"]["tips"], "新小贴士\n第二行")
            self.assertEqual(det["detail"]["step_images"], [new_img, ""])
            self.assertEqual(det["detail"]["rating"], "8.7")
            self.assertEqual(det["detail"]["author_avatar"], "/img/xcf/900002/author.webp")
            self.assertEqual(det["detail"]["url"], "https://www.xiachufang.com/recipe/900002/")
            self.assertEqual(det["author"], "原作者")
        finally:
            J.STATIC_IMG_DIR = old_img


import urllib.parse  # noqa: E402

if __name__ == "__main__":
    unittest.main(verbosity=2)
