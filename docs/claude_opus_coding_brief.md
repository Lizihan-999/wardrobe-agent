# Claude Opus 全栈实现任务书 (Coding Brief)

你好 Claude Opus！请你作为首席全栈工程师，在当前工作目录 `C:\Users\lzh\.gemini\antigravity\scratch\wardrobe-agent` 下，严格按照已通过两轮架构评审冻结的 **`MASTER_PLAN.md` (v2.0)**，完整实现「买前拔草 & 防吃灰买手 Agent」的 **Python FastAPI 后端 (`backend/`)**、**原生微信小程序前端 (`miniprogram/`)**、**自动化验收测试 (`backend/tests/test_acceptance.py`)** 以及 **运行文档 (`README.md`)**。

## 关键实现规范与注意事项

1. **必须先完整阅读 `MASTER_PLAN.md`**：
   - 所有表结构、部分唯一索引、状态枚举、四层幂等逻辑（`Idempotency-Key` + `expected_version` 乐观锁 + `BEGIN IMMEDIATE` 短事务 + SQLite 部分唯一索引）、接口路径与字段命名（金额统一使用非负整数 `*_fen` 分）必须与 `MASTER_PLAN.md` 100% 对齐，禁止自行篡改字段名或简化核心能力。

2. **后端 (`backend/`) 工程质量要求**：
   - 使用当前环境的 Python 3 (`FastAPI` + `SQLAlchemy 2.0` 或原生 `sqlite3` 配合 Pydantic v2 + `Pillow` + `openai.AsyncOpenAI`)。注意：环境为 Python 3.14，请确保代码不依赖已废弃的 Python 旧特性，Pydantic v2 使用 `ConfigDict(extra="forbid")` 约束请求模型。
   - SQLite 连接务必启用：`PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;`。
   - **VLM 推理绝对不能包裹在数据库写事务内**：先读取数据库组装上下文 → 释放/结束只读查询 → 调用 `llm_agent` 或 `mock_agent` → 拿到结构化结果后开启短写事务落库。
   - **`seed.py` 演示种子数据**：在空数据库且 `SEED_DEMO_DATA=true`（默认开启）时，用 `Pillow` (`ImageDraw`) 绘制 8 张美观清晰的服装卡片图片（带柔和底色、大号服装几何剪影/标签文本）保存在 `backend/uploads/demo/` 并注册进 `uploaded_images` 与 `wardrobe_items`（5 件 `active`、2 件 `idle`、1 件 `pending_verify`），同时初始化默认身材档案、2 条启用避雷规则 + 1 条关闭避雷规则、2 条省钱记录。
   - **`mock_agent.py` 高拟真演示引擎**：当 `LLM_API_KEY` 为空且 `MOCK_LLM=true`（默认开启）时，动态查询当前用户数据库中的真实 `wardrobe_items`、`user_profiles`、`pitfall_rules` 来返回真实存在的 `matched_items` / `clash_items` 缩略图、尺码差值分析、PK 对比矩阵、到货终审对比、一图多件真实子区域裁切草稿以及追问结论刷新（例如当追问文本包含“尺码表”或“折后/便宜/99”或补传了图片时，演示刷新 `updated_verdict_card` 并递增 `verdict_revision`！）。
   - **`llm_agent.py` 真实多模态调用**：当配置了 `LLM_API_KEY` 且 `MOCK_LLM=false` 时，将 `uploaded_images` 落盘图片转为 `data:image/jpeg;base64,...` 调用 `AsyncOpenAI(..., timeout=35.0, max_retries=0)`；带 1 次 JSON 格式修复重试；若仍失败或超时，抛出结构化 `502 INVALID_MODEL_OUTPUT` 或 `504 ANALYSIS_TIMEOUT`，**严禁在真实 Key 模式下静默回退假卡片**。

3. **原生微信小程序 (`miniprogram/`) 工程质量要求**：
   - 纯原生微信小程序（`app.js`, `app.json`, `app.wxss`, `project.config.json`, `sitemap.json`），不引入 npm 构建步骤，确保微信开发者工具直接打开 `miniprogram` 目录即可零报错运行。
   - 注意微信小程序 TabBar 配置规范：若不额外生成 PNG 图标文件，`app.json` 的 `tabBar.list` 可以纯文字简洁配置（或用 Python `Pillow` 生成 3 对干净精致的 `48x48` PNG 图标放在 `miniprogram/assets/tabs/` 下并在 `app.json` 中引用，推荐用 `Pillow` 生成真实合法 PNG 图标让视觉更完整！）。
   - 视觉审美：清爽现代买手杂志风（暖米白底色 `#FAF8F5`、深炭黑主字 `#1C1917`、珊瑚红/琥珀黄/翡翠绿红绿灯诊断徽章、圆角卡片与胶囊标签、细腻阴影与清晰留白）。
   - 严格落实小程序防坑细节：
     - `utils/api.js`：统一 `resolveImageUrl`、并发上限 3 的 `uploadImages`（严格 `JSON.parse(res.data)` 并判断 `statusCode`）、自动生成 `Idempotency-Key` 与 `request_id`、超时后支持调用 `GET /api/consult/by-request/{request_id}` 恢复结果。
     - Tab 1 `pages/consult/index`：双人格切换胶囊；`single` / `pk`（含 A/B/C 分槽 + 多图一键 1 图 1 款自动分槽）/ `rescue` **三份独立草稿隔离**；`onShow` 消费 `app.globalData.consultIntent`；分阶段诚实 Loading；`components/verdict-card` 完整渲染；多轮图文追问（支持补图与诊断卡刷新提示）；底部「✂️ 成功拔草」弹窗与「🛒 入手入库」弹窗（PK 支持多选款式及分别指定 `pending_verify` / `active`）；历史记录侧边/底部弹层。
     - Tab 2 `pages/wardrobe/index`：状态与品类双层筛选；`+ 录衣服` 支持单件识别预览入库 & **平铺合照一图多件自动裁切预览勾选批量入库**；单品详情弹窗支持状态切换、`pending_verify` 发起 **「📸 到货试穿 · 7天无理由终审」**（选试穿照直接展示终审诊断卡并一键留下或退货止损）、`idle` 一键跳转盘活、`returned` 一键 **「↩️ 撤销退货」**。
     - Tab 3 `pages/profile/index`：顶部省钱账本双指标看板（总计 + 买前拔草避免支出 + 退货预计止损 + 展开明细与手动新增/作废）；15 秒身材与习惯多选胶囊 + 保存按钮；黄金标杆尺码编辑 + **传历史合身尺码表截图提取预览确认弹窗**（`null` 字段不覆盖旧值）；个人避雷本开关/新增/删除。

4. **自动化测试与自检要求**：
   - 编写完整的 `backend/tests/test_acceptance.py`，覆盖 `MASTER_PLAN.md` 第 5 节列出的全部 8 大类验收场景（不少于 18 个独立测试用例，涵盖幂等连点、PK 多选买 A 退 B 再撤销退货、已关避雷规则不复活、空衣橱 `insufficient_data`、模型幻觉衣橱 ID 过滤、EXIF Orientation=6 旋转与具名 BBox 裁切、多轮追问版本锁、`X-User-Id` 用户隔离等）。
   - 写完代码后，在命令行实际运行 `pytest backend/tests/` 并确保 **100% 全部测试绿色通过**；同时检查小程序所有 `.json` 配置文件为严格合法 JSON、所有页面路径与组件引用无拼写错误。
