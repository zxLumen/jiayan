#!/usr/bin/env python3
"""真语料冒烟：起一个独立临时库实例，真实走一遍 搜索->加菜->提交->汇总->采购。"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("SMOKE_PORT", "8102"))
BASE = f"http://127.0.0.1:{PORT}"


_COOKIE = [None]


def call(method, path, body=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if _COOKIE[0]:
        headers["Cookie"] = "jy_uid=" + _COOKIE[0]
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        sc = r.headers.get("Set-Cookie") or ""
        m = re.search(r"jy_uid=([a-f0-9]{32})", sc)
        if m:
            _COOKIE[0] = m.group(1)
        b = r.read()
        return r.status, (b.decode() if raw else json.loads(b))


def main():
    tmp = tempfile.mkdtemp(prefix="jiayan-smoke-")
    env = dict(os.environ, JIAYAN_DB=os.path.join(tmp, "smoke.db"), JIAYAN_PORT=str(PORT))
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        t0 = time.time()
        while time.time() - t0 < 120:
            try:
                with urllib.request.urlopen(BASE + "/healthz", timeout=1) as r:
                    h = json.loads(r.read())
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise SystemExit("server failed to start")
        boot = time.time() - t0
        print(f"health: {h} boot={boot:.2f}s")
        assert h["recipes"] == h["xcf_recipes"] == h["enriched_recipes"] and \
            h["recipes"] >= 9000 and h["app_search_queries"] >= 2000, h

        # 1) 搜索（含空查询推荐）
        st, home = call("GET", "/api/recipes/search?q=&page=1&page_size=20")
        assert st == 200 and len(home["results"]) == 20 and home["total"] >= 9000 \
            and home["has_more"], home
        print("default browse:", home["total"], "items, page1:",
              [x["name"][:12] for x in home["results"][:4]])
        queries = ["红烧肉", "番茄炒蛋", "可乐鸡翅", "清蒸鲈鱼", "糖醋排骨", "麻婆豆腐",
                   "宫保鸡丁", "酸辣土豆丝", "蒜蓉西兰花", "紫菜蛋花汤", "五花肉", "鸡翅"]
        lat = []
        top1 = {}
        for q in queries:
            t = time.time()
            st, r = call("GET", "/api/recipes/search?q=" + urllib.parse.quote(q) + "&limit=10")
            lat.append((time.time() - t) * 1000)
            assert st == 200 and r["count"] > 0, (q, r)
            top1[q] = r["results"][0]["name"]
        lat.sort()
        print(f"search 12 queries: p50={lat[len(lat)//2]:.1f}ms max={lat[-1]:.1f}ms")
        print("top1:", json.dumps(top1, ensure_ascii=False))

        # 1.5) 访客创建自己的家宴（必须带昵称）
        st, state = call("POST", "/api/events",
                         {"name": "周末家宴", "date": "2026-12-27", "nickname": "阿明"})
        assert st == 200 and state["event"]["role"] == "owner"
        eid = state["event"]["id"]
        # 2) 选两道真菜谱加入家宴
        st, res = call("GET", "/api/recipes/search?q=" + urllib.parse.quote("红烧肉") + "&limit=20")
        hsr = next(x for x in res["results"] if "红烧肉" in x["name"])
        st, det = call("GET", f"/api/recipes/{hsr['id']}")
        print("picked:", det["name"], "| ings:", len(det["ingredients"]), "steps:", len(det["steps"]))
        st, d = call("POST", f"/api/events/{eid}/dishes",
                     {"recipe_id": hsr["id"], "servings": 1, "added_by": "阿明"})
        assert st == 200
        st, res2 = call("GET", "/api/recipes/search?q=" + urllib.parse.quote("番茄炒蛋") + "&limit=20")
        xhs = next(x for x in res2["results"] if "番茄" in x["name"] and "蛋" in x["name"])
        st, d = call("POST", f"/api/events/{eid}/dishes",
                     {"recipe_id": xhs["id"], "servings": 2, "added_by": "妈妈"})
        assert st == 200
        # 3) 已关闭自行新增食谱：只能从菜谱库选菜编辑后加入家宴
        try:
            call("POST", "/api/recipes", {
                "event_id": eid, "name": "外婆的糖拌西红柿", "author": "外婆", "servings": 1,
                "ingredients": ["2个西红柿", "2勺白糖", "适量盐"],
                "steps": ["西红柿切块", "撒糖拌匀冷藏 10 分钟"]})
            raise AssertionError("自行新增食谱应已被关闭（403）")
        except urllib.error.HTTPError as e:
            assert e.code == 403, e.code

        # 3b) 图文详情 + 编辑后加入
        st, res3 = call("GET", "/api/recipes/search?q=" + urllib.parse.quote("红烧肉") + "&limit=10")
        rich = next((x for x in res3["results"] if x.get("image")), None)
        assert rich is not None, "expected an enriched recipe with cover image for 红烧肉"
        assert h.get("enriched_recipes", 0) > 0, h
        print("rich hit:", rich["name"], rich["image"], "rating", rich.get("rating"),
              "cooked", rich.get("cooked"))
        st, det = call("GET", f"/api/recipes/{rich['id']}")
        assert det["detail"] and det["detail"]["url"].startswith("https://www.xiachufang.com/recipe/")
        assert det["detail"]["ingredients_detail"] and det["detail"]["tips"]
        with urllib.request.urlopen(BASE + rich["image"], timeout=10) as r:
            img = r.read()
            assert r.status == 200 and r.headers.get("Content-Type") == "image/webp" and len(img) > 500
        print("detail imgs:", len([x for x in det["detail"]["step_images"] if x]),
              "tips len:", len(det["detail"]["tips"]), "cover bytes:", len(img))
        st, d = call("POST", "/api/recipes", {
            "event_id": eid, "name": "我家改良版红烧肉", "author": "阿明", "servings": 1,
            "ingredients": ["300克五花肉", "1个土豆", "适量盐"],
            "steps": ["改自下厨房菜谱", "少油慢炖"], "from_recipe_id": rich["id"]})
        assert st == 200, d
        edited = next(x for x in d["dishes"] if x["name"] == "我家改良版红烧肉")
        assert edited["ingredients"][0] == "300克五花肉"
        # 编辑后的家宴版本不进全局食谱库
        st, lib = call("GET", "/api/recipes/search?q=" + urllib.parse.quote("我家改良版红烧肉"))
        assert st == 200 and lib["results"] == [], lib

        # 4) 汇总全员食材
        st, agg = call("GET", f"/api/events/{eid}/ingredients")
        print("agg stats:", agg["stats"])
        for it in agg["items"][:14]:
            print(f"  [{it['category']}] {it['name']} {it['qty_text']} <- "
                  + " + ".join(f"{b['dish']} {b['contribution']}" for b in it["breakdown"]))
        assert agg["stats"]["dishes"] == 3 and agg["stats"]["items"] > 5

        # 5) 采购清单：勾选、导出
        first_key = agg["items"][0]["key"]
        st, shop = call("POST", f"/api/events/{eid}/shopping/toggle", {"key": first_key, "checked": True})
        assert shop["stats"]["checked"] == 1
        st, text = call("GET", f"/api/events/{eid}/shopping/export", raw=True)
        print("--- export (head) ---")
        print("\n".join(text.splitlines()[:8]))
        st, shop2 = call("GET", f"/api/events/{eid}/shopping")
        assert sum(1 for x in shop2["items"] if x["checked"]) == 1
        print("SMOKE OK: 3 dishes,", agg["stats"]["items"], "merged items, export", len(text), "chars")
    finally:
        p.terminate()
        try:
            p.wait(timeout=5)
        except Exception:
            p.kill()


if __name__ == "__main__":
    main()
