#!/usr/bin/env python3
"""真语料冒烟：起一个独立临时库实例，真实走一遍 搜索->加菜->提交->汇总->采购。"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("SMOKE_PORT", "8102"))
BASE = f"http://127.0.0.1:{PORT}"


def call(method, path, body=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        b = r.read()
        return r.status, (b.decode() if raw else json.loads(b))


def main():
    tmp = tempfile.mkdtemp(prefix="jiayan-smoke-")
    env = dict(os.environ, JIAYAN_DB=os.path.join(tmp, "smoke.db"), JIAYAN_PORT=str(PORT))
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        t0 = time.time()
        while time.time() - t0 < 30:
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
        assert h["xcf_recipes"] == 23004, h

        # 1) 搜索（含空查询推荐）
        st, home = call("GET", "/api/recipes/search?q=")
        assert st == 200 and len(home["results"]) == 12, home
        print("default recommendations:", [x["name"] for x in home["results"]][:6])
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

        # 2) 选两道真菜谱加入家宴
        st, res = call("GET", "/api/recipes/search?q=" + urllib.parse.quote("红烧肉") + "&limit=20")
        hsr = next(x for x in res["results"] if "红烧肉" in x["name"])
        st, det = call("GET", f"/api/recipes/{hsr['id']}")
        print("picked:", det["name"], "| ings:", len(det["ingredients"]), "steps:", len(det["steps"]))
        st, state = call("GET", "/api/state")
        eid = state["event"]["id"]
        st, d = call("POST", f"/api/events/{eid}/dishes",
                     {"recipe_id": hsr["id"], "servings": 1, "added_by": "小刘"})
        assert st == 200
        st, res2 = call("GET", "/api/recipes/search?q=" + urllib.parse.quote("番茄炒蛋") + "&limit=20")
        xhs = next(x for x in res2["results"] if "番茄" in x["name"] and "蛋" in x["name"])
        st, d = call("POST", f"/api/events/{eid}/dishes",
                     {"recipe_id": xhs["id"], "servings": 2, "added_by": "妈妈"})
        assert st == 200
        # 3) 家庭成员提交一道自家菜
        st, d = call("POST", "/api/recipes", {
            "event_id": eid, "name": "外婆的糖拌西红柿", "author": "外婆", "servings": 1,
            "ingredients": ["2个西红柿", "2勺白糖", "适量盐"],
            "steps": ["西红柿切块", "撒糖拌匀冷藏 10 分钟"]})
        assert st == 200 and len(d["dishes"]) == 3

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
