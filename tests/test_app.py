#!/usr/bin/env python3
"""家宴测试：食材解析 / 汇总 / HTTP 全链路（零依赖 unittest）。"""
import json
import os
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
        self.assertEqual((r["name"], r["basis"], r["qty"], r["unit"]), ("生抽", "u:汤匙", 1.0, "汤匙"))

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
        pork = items["五花肉|mass"]
        self.assertEqual(pork["qty_text"], "1 kg")
        self.assertEqual(len(pork["breakdown"]), 2)
        potato = items["土豆|mass"]
        self.assertEqual(potato["qty_text"], "1.5 kg")  # 500g*1 + 500g*2
        pepper = items["青椒|u:个"]
        self.assertEqual(pepper["qty_text"], "7 个")  # 3 + 2*2
        egg = items["鸡蛋|u:个"]
        self.assertEqual(egg["qty_text"], "6 个")  # 3*2
        salt = items["盐|qual"]
        self.assertEqual(salt["qty_text"], "适量")
        self.assertEqual(len(salt["breakdown"]), 2)
        self.assertEqual(agg["stats"]["dishes"], 3)
        cats = [it["category"] for it in agg["items"]]
        self.assertEqual(cats, sorted(cats, key=J.CATEGORY_ORDER.index))

    def test_serving_half(self):
        agg = J.aggregate_dishes([{"name": "x", "servings": 0.5, "ingredients": ["2个鸡蛋", "200克面粉"]}])
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["鸡蛋|u:个"]["qty_text"], "1 个")
        self.assertEqual(items["面粉|mass"]["qty_text"], "100 g")


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        J.init_db()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), J.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.th = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.th.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def call(self, method, path, body=None, raw=False):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                b = r.read()
                return r.status, (b.decode() if raw else json.loads(b))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_1_health_and_state(self):
        st, d = self.call("GET", "/healthz")
        self.assertEqual(st, 200)
        self.assertTrue(d["ok"])
        st, d = self.call("GET", "/api/state")
        self.assertEqual(st, 200)
        self.assertEqual(d["event"]["name"], "周末家宴")
        self.assertEqual(d["dishes"], [])
        st, html = self.call("GET", "/", raw=True)
        self.assertEqual(st, 200)
        self.assertIn("家宴", html)

    def test_2_submit_recipe_and_menu(self):
        st, d = self.call("GET", "/api/state")
        eid = d["event"]["id"]
        st, d = self.call("POST", "/api/recipes", {
            "event_id": eid, "name": "外婆红烧肉", "author": "小王", "servings": 2,
            "ingredients": ["500克五花肉", "适量盐"], "steps": ["焯水", "炖 1 小时"]})
        self.assertEqual(st, 200)
        self.assertEqual(len(d["dishes"]), 1)
        rid = d["recipe_id"]
        # 重复加同一道菜 → 覆盖份数不重复
        st, d = self.call("POST", f"/api/events/{eid}/dishes", {"recipe_id": rid, "servings": 1, "added_by": "小李"})
        self.assertEqual(st, 200)
        self.assertEqual(len(d["dishes"]), 1)
        self.assertEqual(d["dishes"][0]["servings"], 1)
        # 本地投稿可被检索到
        st, r = self.call("GET", "/api/recipes/search?q=" + urllib.parse.quote("红烧肉"))
        self.assertEqual(st, 200)
        self.assertTrue(any(x["name"] == "外婆红烧肉" and x["source"] == "local" for x in r["results"]))
        # 调份数 & 删除
        did = d["dishes"][0]["dish_id"]
        st, d = self.call("POST", f"/api/event_dishes/{did}", {"servings": 2})
        self.assertEqual(d["dishes"][0]["servings"], 2)
        st, d = self.call("DELETE", f"/api/event_dishes/{did}")
        self.assertEqual(d["dishes"], [])

    def test_3_full_flow_aggregate_and_shopping(self):
        st, d = self.call("POST", "/api/events", {"name": "年夜饭", "date": "2026-12-31"})
        eid = d["event"]["id"]
        st, d = self.call("POST", "/api/recipes", {
            "event_id": eid, "name": "红烧肉", "author": "妈", "servings": 1,
            "ingredients": ["500克五花肉", "2勺生抽", "适量盐"], "steps": ["炖"]})
        st, d = self.call("POST", "/api/recipes", {
            "event_id": eid, "name": "回锅肉", "author": "爸", "servings": 1,
            "ingredients": ["1斤五花肉", "3个青椒", "适量盐"], "steps": ["炒"]})
        st, agg = self.call("GET", f"/api/events/{eid}/ingredients")
        self.assertEqual(st, 200)
        items = {it["key"]: it for it in agg["items"]}
        self.assertEqual(items["五花肉|mass"]["qty_text"], "1 kg")
        self.assertEqual(items["青椒|u:个"]["qty_text"], "3 个")
        self.assertEqual(agg["stats"]["dishes"], 2)

        # 采购勾选持久化
        st, d = self.call("POST", f"/api/events/{eid}/shopping/toggle", {"key": "五花肉|mass", "checked": True})
        self.assertEqual(st, 200)
        self.assertEqual(d["stats"]["checked"], 1)
        st, d = self.call("GET", f"/api/events/{eid}/shopping")
        chk = {it["key"]: it["checked"] for it in d["items"]}
        self.assertTrue(chk["五花肉|mass"])
        self.assertFalse(chk["盐|qual"])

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
        st, d = self.call("POST", "/api/events/99999/shopping/toggle", {"key": "x|mass", "checked": True})
        self.assertEqual(st, 404)
        st, d = self.call("GET", "/api/recipes/999999")
        self.assertEqual(st, 404)
        st, d = self.call("GET", "/api/nope")
        self.assertEqual(st, 404)


import urllib.parse  # noqa: E402

if __name__ == "__main__":
    unittest.main(verbosity=2)
