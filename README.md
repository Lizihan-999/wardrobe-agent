# 买前拔草 & 防吃灰买手 Agent

一个「买前拔草、防吃灰」的穿搭决策 Agent：网购 / 逛街纠结时，用毒舌买手（或温和搭配师）帮你判断该不该买、值不值、会不会吃灰；到货后帮你做 7 天无理由终审；吃灰旧衣帮你盘活或劝断舍离，并把每次「成功拔草 / 退货止损」沉淀为省钱账本与专属避雷本。

- **后端**：Python 3 + FastAPI + SQLAlchemy 2.0 + SQLite + Pillow + OpenAI 兼容多模态调用（`backend/`）
- **前端**：原生微信小程序，零构建依赖（`miniprogram/`）
- **单仓权威规格**：`MASTER_PLAN.md`（v2.0，两轮评审冻结版）

---

## 核心能力

| Tab | 能力 |
|---|---|
| 🧭 鉴款 | 单件鉴款 / 多款 PK（A·B·C 分槽）/ 旧衣盘活；双人格切换（🌶️ 毒舌买手 / 🌿 温和搭配）；多轮图文追问；拔草记账 / 多选入库 |
| 👗 衣橱 | 状态 + 品类双层筛选；单件识别预览入库；一图多件 BBox 自动裁切预览勾选批量入库；到货 7 天无理由终审；盘活 / 撤销退货 |
| 👤 我的 | 省钱账本双指标看板（买前拔草 + 退货止损）+ 手动记账 / 作废；身材与习惯胶囊档案；黄金标杆尺码 + 尺码表截图提取预览合并；专属避雷本 |

三大产品铁律：

1. **零冷启动负担**：空衣橱鉴款绝不误报「孤品」，返回 `insufficient_data`。
2. **毒舌对衣不对人**：只批衣服版型 / 面料 / 洗护，严禁对用户身材外貌羞辱。
3. **防套娃消费**：盘活吃灰旧衣优先复用衣橱现有 `active` 单品，版型灾难直接劝 `declutter`。

---

## 目录结构

```text
wardrobe-agent/
├── MASTER_PLAN.md            # 唯一权威规格（冻结版）
├── README.md
├── docs/                     # 评审文档与任务书
├── backend/
│   ├── requirements.txt
│   ├── .env.example
│   ├── app/                  # main / config / models / schemas / services / routers
│   ├── tests/test_acceptance.py
│   └── uploads/              # 图片落盘目录（运行时生成）
└── miniprogram/
    ├── app.js / app.json / app.wxss
    ├── project.config.json
    ├── sitemap.json
    ├── assets/tabs/          # 81x81 PNG 底栏图标（Pillow 生成）
    ├── utils/                # config.js / api.js / format.js
    ├── components/verdict-card/
    └── pages/consult|wardrobe|profile/
```

---

## 快速开始

### 1. 启动后端

```bash
cd backend
python -m venv .venv && source .venv/Scripts/activate   # Windows；Linux/macOS 用 .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # 按需配置，默认即可开箱即用
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

启动后：

- 健康检查：`GET http://127.0.0.1:8000/api/health` → `{"status":"ok","demo_mode":true,"version":"2.0"}`
- 交互文档：`http://127.0.0.1:8000/docs`
- 首次空库启动且 `SEED_DEMO_DATA=true` 时，会用 Pillow 生成 8 张演示服装卡片（5 件常穿 / 2 件吃灰 / 1 件待收货核验）、默认身材档案、避雷规则与省钱记录。

### 2. 导入小程序

1. 打开微信开发者工具 → 导入项目 → 选择 **`miniprogram/` 目录**。
2. AppID 选择「测试号」（`project.config.json` 已预置 `touristappid`）。
3. 详情 → 本地设置 → 勾选 **「不校验合法域名、web-view（业务域名）、TLS 版本以及 HTTPS 证书」**（本地后端为 `http://127.0.0.1:8000`）。
4. 若后端端口不是 8000，修改 `miniprogram/utils/config.js` 中的 `BASE_URL`。

纯原生小程序，无 npm 构建步骤，导入即可编译预览。

### 3. 跑测试

```bash
cd backend
python -m pytest tests/
```

覆盖幂等连点、PK 买 A 退 B 再撤销退货、避雷规则不复活、空衣橱 `insufficient_data`、模型幻觉衣橱 ID 清洗、EXIF Orientation=6 摆正、具名 BBox 裁切、多轮追问版本锁、`X-User-Id` 用户隔离等 8 大类验收场景。

---

## 环境变量（`backend/.env`）

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./wardrobe.db` | SQLite 路径（相对 `backend/`） |
| `UPLOADS_DIR` | `./uploads` | 图片落盘目录 |
| `LLM_API_KEY` | 空 | 真实多模态模型 Key（OpenAI 兼容） |
| `LLM_BASE_URL` | 空 | 自定义模型网关地址 |
| `LLM_MODEL` | 空 | 模型名 |
| `MOCK_LLM` | `true` | 是否启用高拟真演示引擎 |
| `SEED_DEMO_DATA` | `true` | 空库首启是否写入演示种子数据 |

> 演示模式：`MOCK_LLM=true` 且未填 `LLM_API_KEY` 时，走 `mock_agent.py` 上下文感知演示引擎（读取真实衣橱 / 档案 / 避雷本生成逻辑自洽的诊断卡）。配置了真实 Key 且 `MOCK_LLM=false` 时，走 `llm_agent.py` 真实多模态调用；模型输出非法 JSON 时最多做 1 次修复重试，仍失败返回结构化 `502 INVALID_MODEL_OUTPUT`，绝不静默伪造假卡片。

---

## 后端 API 一览（与 `backend/openapi.json` 一致）

所有请求可携带 `X-User-Id` 头（默认 `1`）；金额统一使用整数「分」（`*_fen`）；决策 / 撤销退货接口强制 `Idempotency-Key` 头 + `expected_version` 乐观锁。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 + 演示模式标记 |
| POST | `/api/upload` | 上传图片（multipart `file`） |
| GET / PUT | `/api/profile` | 读取 / 更新档案（标杆尺码空值不覆盖） |
| POST | `/api/profile/extract-size-chart` | 尺码表截图提取预览（multipart `file` + `target_type`） |
| GET / POST | `/api/profile/savings` | 省钱账本汇总 + 明细 / 手动记账 |
| POST | `/api/profile/savings/{id}/void` | 作废账本记录 |
| GET / POST | `/api/profile/pitfall-rules` | 避雷规则列表 / 新增 |
| PUT / DELETE | `/api/profile/pitfall-rules/{id}` | 开关 / 软删规则 |
| GET / POST | `/api/wardrobe` | 衣橱列表（`status`/`category` 筛选）/ 单件入库 |
| POST | `/api/wardrobe/analyze-multi` | 一图多件 BBox 裁切生成草稿 |
| POST | `/api/wardrobe/multi/confirm` | 勾选草稿批量入库（`draft_ids`） |
| GET / PUT | `/api/wardrobe/{id}` | 单品详情 / 更新 |
| POST | `/api/wardrobe/{id}/undo-return` | 撤销退货（恢复主力 + 作废止损记录） |
| POST | `/api/consult/analyze` | 发起鉴款 / PK / 盘活 |
| POST | `/api/consult/verify-arrival` | 发起 7 天无理由到货终审 |
| GET | `/api/consult/by-request/{request_id}` | 超时 / 中断后按 `request_id` 找回会话 |
| GET | `/api/consult` | 会话历史列表 |
| GET | `/api/consult/{id}` | 会话详情（含多轮消息） |
| POST | `/api/consult/{id}/followup` | 多轮图文追问（可刷新诊断卡） |
| POST | `/api/consult/{id}/decision` | 统一决策接口（`bacao`/`buy`/`keep_arrival`/`return_arrival`/`confirm_rescue`/`declutter_item`） |

统一错误体：`{"error": {"code", "message", "retryable", "request_id"?, "details"?}}`。

---

## 金额口径（防虚高记账）

- 金额统一整数「分」：`¥199.00 = 19900`，`null` 表示价格未知。
- **单件拔草**：默认预填识别价 `detected_price_fen`，可修改。
- **多款 PK 全员拔草**：弹窗让用户点选「原本最可能买的那一款」带出其价格，**严禁 A+B+C 直接相加虚增账本**。
- **多款 PK 买 A 弃 B/C**：只 `buy` 入库 A，未买的款式不自动算省钱。
- **账本看板**：总省钱/止损 = 「买前拔草避免支出」+「到货退货预计止损」（严格过滤 `voided_at IS NULL`）。
