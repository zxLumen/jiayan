# 家宴 (jiayan) · 家庭聚会食谱应用

一句话：**搜下厨房菜谱 → 全家提交拿手菜 → 自动汇总全员食材 → 一键生成可勾选的采购清单**。

零第三方依赖：Python 3.12 标准库（`http.server` + `sqlite3`）+ 原生 JS 单文件前端。

**线上：https://jiayan.zxlumen.cn**（2026-12-27 发布：宿主机 systemd `jiayan.service` 监听 0.0.0.0:8101，Caddy 站点块 `docker/caddy/sites/jiayan.caddy` 反代 `host.docker.internal:8101`，ufw 仅放行 172.16.0.0/12；回滚见文末）。

## 跑起来

```bash
cd /home/ubuntu/Projects/jiayan
python3 server.py
# 打开 http://127.0.0.1:8101   （默认只监听 127.0.0.1，端口 JIAYAN_PORT 可改）
```

首次启动会把 `data/xcf_recipes.jsonl.gz` 导入 `jiayan.db`（23,004 条，约 3.3s）。之后秒起。

```bash
python3 tests/test_app.py     # 13 个单测 + HTTP 全链路，约 0.5s
python3 tests/smoke_real.py   # 真语料冒烟：搜索/加菜/提交/汇总/采购导出
```

## 四个功能（对应四个页签）

| 页签 | 做什么 | 接口 |
|---|---|---|
| 找菜谱 | 检索下厨房菜谱（名称/食材/做法全文匹配 + 相关度排序）：结果带封面缩略图、评分、做过人数；详情含封面大图、作者/头像、评分/做过/收藏/浏览/难度/耗时/发布时间、用料+用量、**带步骤图的做法**、小贴士、分类标签、下厨房原帖链接；选份数加入家宴 | `GET /api/recipes/search?q=`、`GET /api/recipes/:id`、`GET /img/xcf/...`、`POST /api/events/:id/dishes` |
| 提交食谱 | 家人填自家拿手菜（菜名/份数/食材每行一条/做法可选），落库并加入当前家宴菜单；**任意检索结果可「✎ 编辑后加入」——改菜名/份数/食材/做法后保存为自家版本（`adapted_from` 记录原谱、沿用原封面）再加入家宴**；菜单可调份数、移除 | `POST /api/recipes`（支持 `from_recipe_id`）、`POST /api/event_dishes/:id`、`DELETE /api/event_dishes/:id` |
| 食材汇总 | 解析每道菜每份食材（中文数量/单位/适量），按份数放大后合并同类项：kg/g/斤/两 归一，ml/L 归一，计数单位同名合并，「适量」单独列；每项可追溯到哪道菜贡献了多少 | `GET /api/events/:id/ingredients` |
| 采购清单 | 按超市分区（肉蛋/水产/蔬菜菌菇/水果/主食豆制品/调料干货/其他）分组，勾选已买（落库），进度条，复制/导出纯文本清单 | `GET /api/events/:id/shopping`、`POST .../shopping/toggle`、`POST .../shopping/reset`、`GET .../shopping/export` |

聚会维度：`GET /api/state`、`POST /api/events` 支持多个聚会（如「周末家宴」「年夜饭」）切换，数据互不串。

## 数据来源

- 下厨房菜谱语料：[`xzm1999/XiaChuFang_Recipe_Corpus`](https://huggingface.co/datasets/xzm1999/XiaChuFang_Recipe_Corpus)（MIT，全量 1,520,327 条）。
- 本地切了前 30MB（约 1.5%），清洗后 **23,004 条**、去重、含食材与步骤，平均 7.2 条食材 / 6.7 步，gzip 后 9.5MB：`data/xcf_recipes.jsonl.gz`。
- **为什么不是实时抓下厨房**：从本机直连 `www.xiachufang.com` 的搜索/详情页一律 404 或 302 到 `/auth/humancheck_captcha/`（人机验证），不打算绕验证码，所以用公开语料离线建库。**2026-12-27 拍板：保持离线语料，不接实时。**
- 语料是静态快照，不含「点赞/收藏/发布时间」等元数据；想换更大切片改 `build` 步骤重导即可。

### 热度榜前 10 万 + 全量浏览（2026-12-28 晚）

- **没有官方热度排名接口**：实测 App 搜索接口的 `order_by/sort/order` 全部被忽略、网页排行榜页 404。改为「撒网取候选 → 本地按做过人数排序」：202 个常用字/食材词逐页拉满（每词最多 1000 条）叠加原有 2,290 词查询，候选池 **137,349 条**，按 `做过人数` 降序取 **前 100,000 条**（`scripts/harvest_broad.py` + `build_rank_cards.py` → `data/fresh/rank_cards.jsonl.gz`）。
- 目录合入后共 **100,453 条**：**16,911 条完整图文**（Top 1 万全部补齐：新增 5,724 条详情 + 64,254 张步骤/头像图；缺图引用 5）+ **83,542 条卡片型**（封面 + 菜名 + 作者 + 评分 + 做过人数 + 用料名；详情页标注「完整做法待补全」）。
- 封面：Top 10 万封面下载 73,806 张（复用已有封面），失败 9；`static/img/xcf` 共 416,209 个 webp / 4.9GB。
- 没搜索词时默认浏览改为**按做过人数排名**（`ORDER BY heat DESC, id`，热再同分按 id），Top：蛋挞 70,162 → 糖醋排骨 57,135 → 曲奇 46,627 → 全蛋版蛋挞 46,463；分页 20/页 共 5,023 页，查询 0.13–0.17s（建了 `(source, heat DESC, id)` 索引）。
- 搜索：App 快照结果仍按 App 原序在前；本地兜底/补充结果按匹配分 + 做过人数热度加权排序。

### 搜索快照（下厨房 App 搜索，一次性抓取 · 离线 · **运行期绝不调线上接口**）

> 2026-12-28 起家宴的检索由「旧语料离线全文」升级为「下厨房 App 搜索快照」：
- 一次性抓取（`scripts/harvest_appsearch.py`）：2,290 个查询词（常见菜名/食材/语料高频菜名 + 77 个水产海鲜/高端食材词：小青龙、波士顿龙虾、澳龙、帝王蟹、和牛…）逐个调 App 搜索接口取前 20 名 → 36,928 条候选卡片；再按「出现位置加权 + 做过人数」选 **11,189 条**离线目录（其中 11,187 条有完整详情，2 条下厨房详情已失效）。
- 补详情/图片（`scripts/harvest_fresh_details.py` + `download_images.py`）：新增 8,272 条详情、下载 **86,835 张**新图（复用 2,921 张），全部图片引用 0 缺失；与旧详情合并由 `scripts/build_fresh_bundle.py` 生成离线包。
- 运行期行为：搜索先查本地 `app_search` 表（查询词 → 下厨房 App 同序 id 列表，支持「XX的做法」后缀归一），再把本地全文匹配（10,003 条目录 + 本人家宴的家人投稿，支持缺字/多字二字片段容错）按分数接在后面、按 id 去重，**返回全量排名结果并分页**（`GET /api/recipes/search?q=&page=1&page_size=20`，返回 total/page/page_size/has_more，每条带 rank，App 来源带 app_rank；page_size 上限 60；前端每页 20 条，上一页/下一页 + 页码跳转）。**没搜索词时直接分页浏览全量目录**（当前 11,187 条 · 559 页，按目录排名/写入顺序），不再只显示 12 条推荐。**不调用任何外网接口**。
- 去重与迁移：一个下厨房菜谱只保留一条（旧版 23,003 行只有 20,503 个不重复菜谱、重复 2,500 行；现在 10,003 行 = 10,003 个 xcf_id，无重复）；`event_dishes` 按 xcf_id 迁移（线上 11 条家宴菜全部保留），本地投稿 `adapted_from` 同步重映射。
- 实测「可乐鸡翅」：返回 5 条，第 1 条 `102203515` 冇伱灬冇我（8.3 分 / 21,835 人做过）唯一不重复，顺序与下厨房 App 搜索结果一致（旧版是同一作者重复 7 条 + 2017 旧语料）；「红烧茄子 / 红烧肉 / 番茄炒蛋」Top 也与 App 同序。
- 离线包：`data/fresh/appsearch.jsonl.gz`（2,208 查询，84KB）、`catalog.txt`（10,005 ids，100KB）、`details_all.jsonl.gz`（10,003 条详情，12MB）、`cards.jsonl.gz`（候选统计，5.8MB）。图片 `static/img/xcf/` 累计 26.8 万 webp / 2.7GB（不入 git）。旧 `data/full/*` 与 23,004 条语料保留为兜底（有 fresh 包时不会加载）。

### 历史：旧语料全量图文（2026-12-27，已被上面的离线搜索快照取代，仅作兜底）

- 来源：下厨房 App 公开接口（搜索 `/v2/search/universal_search_v2.json` + 详情 `/v2/recipes/show_v2.json`），不是网页抓取（网页端被人机验证拦截）。
- 全量流程（`scripts/harvest_search.py` → `harvest_details.py` → `download_images.py`，三个独立进程避免 GIL 互抢）：
  1. **搜索**：语料 23,004 条去重得 21,289 个菜名，逐个搜索取最匹配一条：精确同名 **17,486**、规范化同名 233、修补 50、近似 top1 **3,519**、无结果 1（`下饭菜`，保留纯文本）。
  2. **详情**：实际用到 **20,503 条**下厨房菜谱详情（20,505 条落盘），覆盖 **23,003 / 23,004** 道菜（99.996%）。近似匹配的菜在详情页会标注「下厨房对应原谱：《…》（近似匹配）」，不冒充原谱。
  3. **图片**：**封面 20,497 张 + 步骤图 135,048 张 + 作者头像 20,500 张 = 176,054 个引用**（实际 18.1 万个 webp 文件，约 **1.8GB**，存 `static/img/xcf/<下厨房id>/`；`/img/xcf/...` 直出 + 7 天强缓存；路径穿越已拦截）。个别图片 CDN 已失效（31 个引用）已自动置空不出破图。
- 每条详情搬到本机的内容：**用料明细（名称+用量，154,200 条）**、**分步做法（156,841 步，多数带步骤图）**、**小贴士（11,249 条）**、**评分（8,073 条）/ 做过·收藏·浏览·评论数**、**难度/耗时/发布时间**、**分类/荣誉标签**、**作者+头像**、**下厨房原帖 URL**。
- 落盘：`data/full/search.jsonl.gz`（菜名→下厨房 id 匹配表，1.07MB）、`details.jsonl.gz`（20,505 条详情，19.8MB）、`img_jobs.jsonl.gz`（图片清单，4.2MB）。`import_full_details()` 首启幂等挂载到 `recipes`（`xcf_id`/`image`/`detail_json` 列），约 7s。图片目录不入 git（`.gitignore`），可用 `scripts/download_images.py` 按清单补回。
- 检索：全部 2.3 万条菜谱常驻内存做内存检索（warm ~35ms/次，冷启动首次 ~0.8s 装载）；带图文详情的排序 +30，同名菜优先展示有图版本。
- 版权归原作者所有，仅家庭自用；页面保留「下厨房原帖 ↗」外链署名。

## 食材解析规则（`server.py`）

- 支持 `500克五花肉`、`1kg羊肉`、`1斤排骨`、`二两生姜`、`2个番茄`、`两片姜`、`半根黄瓜`、`1/2个洋葱`、`2-3个干辣椒`（区间取上限，采购宁多勿少）、`盐 适量`、`五花肉（切块）500克`（括号内容记为备注）。
- 重量归一克（kg/千克/公斤/g/克/斤/两/磅/mg），体积归一毫升（L/升/ml/毫升），计数单位同名合并；`适量/少许/待定` 等归为「适量」，合并时保留来源明细。
- 分节标题（`【烫种】`）自动跳过；数字开头但不是数量的菜名（`三文鱼`、`八角`）不会被误拆。
- **按食材名合并**：合写食材（`生抽，老抽，料酒`、`盐、白糖`）按标点拆成单项；“适量/少量/少许”与同食材的定量合并显示为 `2 勺 + 适量`；语料丢数字只剩单位的行（`克盐`、`片姜`、`勺生抽`、`个鸡蛋`）去掉单位按适量；`葱姜蒜/葱姜` 组合拆开；同物异名归一（盐/食盐、糖/白糖/细砂糖、油/食用油/植物油、蒜/大蒜/蒜瓣、姜/生姜/姜片、葱/小葱/香葱、鸡蛋/土鸡蛋）；推荐/可省略的说明文字（`可以放，也可以不放…`）不入清单。
- 采购勾选按食材名 + 旧 key（`生抽|u:勺`）自动兼容迁移。
- 计数单位同义归一（汤勺/汤匙/大勺/大匙/瓷勺→勺，茶匙/茶勺→小勺，只→个，粒→颗，小块/大块→块，小段/大段→段，小根/大根→根，小朵/大朵→朵…）；英文单位（teaspoon/tbsp/cup/gram/oz）转中文；食材名末尾数字剥离（`生抽1`/`盐4`→生抽/盐，`细砂糖1`/`细砂糖2` 会合并）。
- **统一的用料清洗**（`server.normalize_detail_ingredients` + `normalize_amount`，`fix_ingredients_fresh.py` 全量重算 10,003 条详情、78,745 条用料明细，`harvest_all.parse_detail` 新抓也走同一函数）：名称尾数字+纯单位（`生抽1`/`勺`→生抽/1勺）、纯单位（`盐`/`克`→适量）、序号前缀（`1.花椒`）、括号备注（`胡椒粉（或五香粉）`）、名称自带数量（`60克左右的鸡蛋`/`1只`→鸡蛋/1只）、口语用量（一小块、小半勺→0.25勺、大半勺→0.75勺、1勺半→1.5勺、各1个→1个、十几粒→15粒、一小勺、一整个）、范围（2一3个→2-3个）、分数/全角/英文/表情符号说明（👇/可选/根据口味→适量 或剔除）；审计结果：10,003 条详情的 78,745 条明细里裸单位用量 0、不可解析用量 0、垃圾名称 0（仅 5 条作者写的长备注如「300克偏肥一点的不带皮五花肉」原样保留）。
- 份数支持 0.25–50（步进 0.5），乘到每一条数量上；「适量」不随份数变。

## 设计取舍

- **单文件服务 + SQLite**：一个进程、一个库（`jiayan.db`），不要构建步骤，不要 npm/pip。
- **访客隔离（无账号）**：每个访客由 HttpOnly Cookie `jy_uid`（32 位随机 hex）标识；家宴（events）通过 `event_members` 只对成员可见，所有家宴接口（食材/汇总/采购/菜单/加菜）都校验成员身份，越权返回 403。**创建家宴与通过链接加入都必须填昵称**（1–16 字，存 `event_members.nickname`，加菜 `added_by` 用成员昵称）。创建人（owner）可生成/复制邀请链接 `/?invite=<token>`、可重置链接（旧链接立即失效，已加入成员不受影响）；成员还能查看/加菜但不能重置链接。家人投稿（`source=local` 菜谱）归属 `owner_event_id`，只有该家宴成员能搜到/打开/用于其它家宴。旧数据（无归属的 1、2 号家宴）不对外可见，凭邀请链接加入，第一个用链接加入的人自动成为创建人。
- **采购只到清单**：不接生鲜电商下单（无 API/账号），产出是微信群可粘贴的纯文本清单。
- **服务端校验所有写接口**：长度/范围/存在性检查，请求体上限 64KB，错误统一 JSON。

## 管理后台

- 地址：**https://jiayan.zxlumen.cn/admin**；默认账号 `admin` / 密码 `demo123`（可用环境变量 `JIAYAN_ADMIN_USER` / `JIAYAN_ADMIN_PASS` 覆盖）；登录后发 7 天 HttpOnly cookie `jy_admin`，会话存 `admin_sessions` 表；登录失败/成功都记审计。未登录访问 `/api/admin/*` 一律 401。
- 能看什么：① 概览：访客数/家宴数/成员关系/家人投稿/操作记录/今日操作/下厨房菜谱 + 最近 20 条操作；② **访客**：昵称、UID、首次/最近来访、IP、UA、创建家宴数、参与家宴数、投稿数、操作数，点开看其参与/创建的家宴、投稿菜谱、最近 100 条操作；③ **家宴**：ID/名称/日期/创建人/成员数/菜数/投稿数/邀请链接，点开看成员（角色/UID/加入时间）、菜单（份数/添加人/来源）、本家宴投稿、操作记录；④ **投稿菜谱**：所有 `source=local` 的家人投稿/改编菜谱（作者/所属家宴/投稿人/食材/步骤数/时间）；⑤ **操作记录**：可按访客 UID、家宴 ID、动作类型筛选，最新 300 条（时间/访客/动作/家宴/详情/IP）。
- 记录的动作：`event_create` 创建家宴、`event_join` 加入家宴、`invite_rotate` 重置邀请链接、`dish_add` 加菜、`dish_remove` 移出菜、`dish_servings` 改份数、`recipe_submit` 投稿/改编食谱、`shopping_toggle` 采购勾选、`shopping_reset` 清空勾选、`admin_login_ok/fail` 管理员登录。访客表 `visitors` 记录首次/最近来访、IP、UA、昵称（`/api/state` 自动 touch）。
- 历史回填：上线管理后台前的成员/加菜记录已按原时间补为「历史回填」审计条目（18 条）；之前访客没有操作明细的部分无法追溯。

## 目录

```
server.py               服务 + 解析/汇总/检索逻辑
static/index.html       单页前端（四页签，无外链）
static/img/xcf/<id>/    全量下厨房图片：cover.webp / stepN.webp / author.webp（18.1 万文件 / 1.8GB，不入 git）
data/xcf_recipes.jsonl.gz   下厨房语料切片（23,004 条）
data/full/search.jsonl.gz   21,289 个菜名 → 下厨房 id 匹配表
data/full/details.jsonl.gz  20,505 条下厨房图文详情
data/full/img_jobs.jsonl.gz 17.6 万条图片下载清单
data/fresh/appsearch.jsonl.gz  下厨房 App 搜索快照：2,208 个查询 → 有序 id 列表（运行期检索用）
data/fresh/catalog.txt      离线目录 10,005 个下厨房 id
data/fresh/details_all.jsonl.gz 目录内 10,003 条详情（封面/步骤图/用料/小贴士/评分…）
data/fresh/cards.jsonl.gz   35,913 条候选卡片统计（留档）
scripts/harvest_appsearch.py 一次性抓 App 搜索快照（2,213 查询 × Top20）
scripts/harvest_fresh_details.py 补齐新目录详情（8,272 条）
scripts/build_fresh_bundle.py 合并旧/新详情、清理缺图引用、打包离线 bundle
scripts/download_images.py  下载图片（keep-alive 连接池，支持 --jobs/--done）
scripts/harvest_search.py / harvest_details.py / harvest_all.py / repair_unmatched.py  旧版全量图文脚本（留档）
scripts/harvest_xcf.py      早期 700 条版采集脚本（留档）
data/xcf_enriched.jsonl.gz / data/full/*  旧版语料图文（兜底用）
tests/test_app.py       14 个测试
tests/smoke_real.py     真语料+图文端到端冒烟
deploy/jiayan.service   systemd 单元
deploy/jiayan.caddy     Caddy 站点块（已发布 jiayan.zxlumen.cn）
jiayan.db               运行时生成（已 gitignore，全量图文后约 135MB）
```

## 发布 / 回滚（2026-12-27 已执行）

- 服务：`/etc/systemd/system/jiayan.service`（来自 `deploy/jiayan.service`），`systemctl status jiayan`；日志 `journalctl -u jiayan -n 50`。
- 入口：`/home/ubuntu/zxLumen-Blog/docker/caddy/sites/jiayan.caddy`（live 仓库 commit `deee2ce`），`docker exec docker-caddy-1 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile` 后 `caddy reload`。
- 防火墙：`ufw allow from 172.16.0.0/12 to any port 8101 proto tcp`（与 douying 8099 同款）。
- 回滚：删 `docker/caddy/sites/jiayan.caddy` → `caddy validate && caddy reload`；`sudo systemctl disable --now jiayan`；`sudo ufw delete allow from 172.16.0.0/12 to any port 8101 proto tcp`。（DNS 记录 jiayan → 103.205.240.62 可留）
