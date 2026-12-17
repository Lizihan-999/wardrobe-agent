# 买前拔草 & 防吃灰买手 Agent

受邀内测版 2.1 支持截图鉴款、多款比较、到货留退复核和再次购物时参考本人确认的经验。内测实施、部署、验收与限制见 [内测手册](docs/BETA.md)。本地源码默认连接演示服务，禁止直接对公网开放。

- **后端**：Python 3 + FastAPI + SQLAlchemy 2.0 + SQLite + Pillow + OpenAI 兼容多模态调用（`backend/`）
- **前端**：原生微信小程序，零构建依赖（`miniprogram/`）
- [原始产品方案](MASTER_PLAN.md) 保留 v2.0 设计记录。内测差异见 [2.1 手册](docs/BETA.md)。

---

## 核心能力

| Tab | 能力 |
|---|---|
| 🧭 鉴款 | 单件鉴款 / 多款 PK（A·B·C 分槽）/ 旧衣盘活；双人格切换（🌶️ 毒舌买手 / 🌿 温和搭配）；多轮图文追问；拔草记账 / 多选入库 |
| 👗 衣橱 | 状态 + 品类双层筛选；单件手动入库；一图多件 BBox 自动裁切预览勾选批量入库；到货复核并手动确认退货日；盘活 / 撤销退货 |
| 👤 我的 | 省钱账本双指标看板（买前拔草 + 退货止损）+ 手动记账 / 作废；身材与习惯胶囊档案；黄金标杆尺码 + 尺码表截图提取预览合并；专属避雷本 |

三大产品铁律：

1. **零冷启动负担**：空衣橱鉴款绝不误报「孤品」，返回 `insufficient_data`。
2. **毒舌对衣不对人**：只批衣服版型 / 面料 / 洗护，严禁对用户身材外貌羞辱。
3. **防套娃消费**：盘活吃灰旧衣优先复用衣橱现有 `active` 单品，版型灾难直接劝 `declutter`。

---

## 目录结构

```text
wardrobe-agent/
├── MASTER_PLAN.md            # v2.0 原版设计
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
    └── pages/entry|consult|wardrobe|profile/
```

---

## 在本机运行演示

### 1. 启动后端

```bash
cd backend
python -m venv .venv
# Windows PowerShell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# Linux 或 macOS 下将上面的解释器换为 .venv/bin/python
```

启动后：

- 健康检查：`GET http://127.0.0.1:8000/api/health` → `{"status":"ok","demo_mode":true,"version":"2.1","model":null}`
- 交互文档：`http://127.0.0.1:8000/docs`
- 演示空库首次启动且 `SEED_DEMO_DATA=true` 时，会导入仓库自带的服装样图、示例衣橱、身材档案、避雷规则与省钱记录。

### 2. 导入小程序

1. 打开微信开发者工具 → 导入项目 → 选择 **`miniprogram/` 目录**。
2. 选择有权限的 AppID 或测试号。项目里的 AppID 需要在微信后台核对。
3. 详情 → 本地设置 → 勾选 **「不校验合法域名、web-view（业务域名）、TLS 版本以及 HTTPS 证书」**（本地后端为 `http://127.0.0.1:8000`）。
4. 若后端端口不是 8000，修改 `miniprogram/utils/config.js` 中的 `BASE_URL`。

纯原生小程序，无 npm 构建步骤，导入即可编译预览。

### 3. 跑测试

```bash
cd backend
python -m pytest -s tests/
cd ..
node --test tests/miniprogram.test.js
```

覆盖幂等连点、PK 买 A 退 B 再撤销退货、避雷规则不复活、空衣橱 `insufficient_data`、模型幻觉衣橱 ID 清洗、EXIF Orientation=6 摆正、具名 BBox 裁切、多轮追问版本锁、`X-User-Id` 用户隔离等 8 大类验收场景。

---

## 环境变量

本地演示可直接用默认配置，参见 [演示模板](backend/.env.example)。仅用于本机的演示库和图片位于 `backend/wardrobe.db` 和 `backend/uploads/`。内测需要独立目录、微信凭据和模型配置，参见 [服务端模板](backend/.env.beta.example)。内测拒绝启用演示模型或种子数据。体验包用 [构建脚本](deploy/build_beta.py) 单独生成。

## 后端 API 一览（与 `backend/openapi.json` 一致）

内测除健康检查和登录外均需服务端签发的 `Authorization: Bearer <token>`。只有演示版读取 `X-User-Id`。金额使用整数分。决策和撤销退货需要 `Idempotency-Key` 及相应版本号。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 + 演示模式标记 |
| POST | `/api/account/login`、`/api/account/logout` | 微信临时码和邀请码登录、退出 |
| DELETE | `/api/account/me` | 注销、删除在线数据 |
| GET | `/uploads/{path}` | 按图片归属返回私有图片 |
| GET | `/api/consult/demo-samples` | 仅本地演示开放 |
| PUT | `/api/consult/{id}/feedback` | 保存该次建议是否有用 |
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
| POST | `/api/consult/verify-arrival` | 发起到货留退复核 |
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
