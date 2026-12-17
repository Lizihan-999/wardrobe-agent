# 「买前拔草 & 防吃灰买手 Agent」微信小程序总方案 (Master Plan v2.0 · Codex 联合评审定稿版)

> 本文保存 v2.0 设计背景。受邀内测 2.1 的账号、图片、模型、期限、费用与验收要求见 [内测手册](docs/BETA.md)。

> 本方案已完成两轮架构与交互联合评审（详见 `docs/codex_review_round1.md` 与 `docs/codex_review_round2.md`），所有状态机、幂等性、多模态坐标契约与微信小程序真机边界均已冻结，作为编码实现的唯一权威规格（Single Source of Truth）。

---

## 1. 核心定位与完整业务闭环

### 1.1 核心痛点与产品原则
- **解决痛点**：网购/逛街挑衣服纠结、害怕货不对板（模特摆拍滤镜/面料廉价难伺候/尺码盲猜）、到货凑合留下最后堆在衣柜吃灰。
- **三大产品铁律**：
  1. **零冷启动负担**：空衣橱第 1 秒就能用（空衣橱时绝不误报“孤品警告”，而是提示 `insufficient_data`）。
  2. **毒舌对衣不对人**：`spicy`（毒舌买手模式）狠批衣服版型猫腻、面料溢价和洗护痛点，**严禁对用户身材外貌进行任何羞辱性评价**；`gentle`（温和搭配师模式）重在实操盘活指导。
  3. **防套娃消费**：盘活吃灰旧衣时，强制优先使用衣橱现有 `active`（常穿主力）单品；若衣服本身版型灾难，直接劝断舍离（`declutter`）。

### 1.2 三维度状态解耦与流转矩阵（冻结版）

将会话决策（`ConsultSession`）、实物生命周期（`WardrobeItem`）、省钱账本（`SavingRecord`）彻底解耦：

- **`ConsultSession.mode`**：`single` | `pk` | `rescue` | `verify_arrival`
- **`ConsultSession.decision_status`**：
  - `single` / `pk` 允许：`pending` → `bacao` | `bought` | `dismissed`
  - `verify_arrival` 允许：`pending` → `kept` | `returned` | `return_undone` | `dismissed`（注：撤销退货后原终审会话转为终态 `return_undone`，严禁回退为 `pending`；若后续再次退货须新建终审会话）
  - `rescue` 允许：`pending` → `rescued` | `decluttered` | `dismissed`
- **`WardrobeItem.status`**：
  - `pending_verify`（📦 网购待收货试穿核验）
  - `active`（🔥 常穿主力）
  - `idle`（🕸️ 吃灰闲置）
  - `returned`（🔙 已退货止损，默认不计入日常衣橱总数与搭配推荐，可在筛选“已退货/归档”中查看并支持一键撤销退货）
  - `archived`（🗃️ 已断舍离归档，不参与日常搭配推荐与撞款检查）

| 用户闭环动作 | `consult_sessions` | `wardrobe_items` | `saving_records` | `pitfall_rules` |
|---|---|---|---|---|
| 发起鉴款/PK/终审/盘活 | 新建 `pending` | 不变 | 不变 | 不变 |
| 买前确认拔草 (`bacao`) | `pending → bacao` | 不创建 | 新增 `record_type='bacao'` | 写入勾选规则（若同 `rule_key` 已存在且被用户手动关闭，**保持关闭不自动启用**） |
| 买前确认入手 (`buy`) | `pending → bought` | 按 `choices` 创建 1~3 件（`pending_verify` 或 `active`） | 不变 | 不变 |
| 到货终审留下 (`keep_arrival`) | 终审会话 `pending → kept` | 目标单品 `pending_verify → active` | 不变 | 不变 |
| 到货终审退货 (`return_arrival`) | 终审会话 `pending → returned` | 目标单品 `pending_verify/active → returned` | 新增 `record_type='return'`（退货预计止损） | 写入勾选规则 |
| 撤销退货 (`undo-return`) | 原终审会话 `returned → return_undone` | 目标单品 `returned → active` | 原记录设 `voided_at=now` 作废 | 保留已沉淀规则不误删 |
| 旧衣确认盘活 (`confirm_rescue`) | 盘活会话 `pending → rescued` | 目标单品 `idle → active` | 不变 | 不变 |
| 旧衣确认断舍离 (`declutter_item`) | 盘活会话 `pending → decluttered` | 目标单品 `idle → archived` | 不变 | 不变 |

### 1.3 省钱账本防虚高记账口径（金额统一存整数“分” `*_fen`）
- 所有后端存储与接口传输金额统一使用非负整数 **`fen`（人民币分，如 ¥199.00 = `19900`）**，`null` 表示价格未知，`0` 表示零元；前端统一格式化为 `¥199` 或 `¥199.50`。
- **单件拔草**：默认预填识别价格 `detected_price_fen`，用户可修改确认。
- **多款 PK 全员拔草**：严禁将 A+B+C 价格直接相加虚增账本！前端弹窗让用户点选“原本最可能买的那一款”带出其价格（或手动输入预计支出金额）。
- **多款 PK 买了 A、放弃 B/C**：只执行 `buy` 入库 A，不自动把未买的 B/C 算作省钱。
- **账本看板双指标展示**：展示「总省钱/止损金额」，并拆分为 **「买前拔草避免支出」** 与 **「到货退货预计止损」** 两项统计（统计时严格过滤 `voided_at IS NULL`）。

---

## 2. 数据库模型与四层幂等设计 (`backend/app/models.py`)

使用 **SQLite**（连接启用 `PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;`）。所有表包含 `user_id: int`（通过 FastAPI `Depends(get_current_user_id)` 从请求头 `X-User-Id` 解析正整数，缺省为 `1`，非法值返回 `400`，严禁从请求 Body 读取 `user_id`）。

### 2.1 数据表清单（8 张核心表）

1. **`uploaded_images`**：
   - `image_id` (String PK, 如 `img_a1b2c3d4`), `user_id` (Int), `storage_path` (String, 服务端相对磁盘路径), `image_url` (String, 如 `/uploads/20261215/img_a1b2c3d4.jpg`), `width` (Int), `height` (Int), `file_size` (Int), `created_at` (DateTime).
   - **规范**：上传时立即用 `Pillow` 校验图像格式魔数与像素上限（`<= 25,000,000` 像素，单文件 `<= 10MB`），执行 `ImageOps.exif_transpose` 摆正方向、转换为 RGB（剥离 GPS 等敏感 EXIF）、长边缩放至 `<= 1600px` 后落盘。该落盘图即为后续发送给 VLM 及 `BBox` 裁切的**唯一像素坐标基准**！业务接口一律传 `image_id`，严禁接受任意文件路径。

2. **`user_profiles`**：
   - `user_id` (Int PK), `height_cm` (Float nullable), `weight_kg` (Float nullable), `skin_tone` (String default `""`), `body_traits_json` (Text JSON list), `lifestyle_prefs_json` (Text JSON list), `top_benchmark_json` (Text JSON object: `shoulder/bust/length/sleeve/note`), `bottom_benchmark_json` (Text JSON object: `waist/hip/length/note`), `default_persona` (String `"spicy"|"gentle"`), `updated_at` (DateTime).

3. **`pitfall_rules`**：
   - `id` (Int PK), `user_id` (Int), `rule_key` (String: Unicode NFKC 规范化+去首尾及多余空白的小写键), `rule_text` (String), `source` (`"manual"|"bacao"|"return"`), `source_session_id` (Int nullable), `is_active` (Bool default True), `deleted_at` (DateTime nullable), `created_at` (DateTime).
   - 唯一索引：`CREATE UNIQUE INDEX uq_user_rule_key ON pitfall_rules(user_id, rule_key);`（若已软删，用户手动新增可恢复；若自动决策命中已存在且 `is_active=0` 或 `deleted_at IS NOT NULL` 的规则，不强行重新开启）。

4. **`wardrobe_items`**：
   - `id` (Int PK), `user_id` (Int), `name` (String), `image_id` (String FK), `image_url` (String), `category` (`"top"|"bottom"|"outer"|"dress"|"shoes_acc"`), `color` (String), `seasons_json` (Text JSON list, 如 `["春","秋"]`), `tags_json` (Text JSON list), `care_note` (String default `""`), `status` (`"pending_verify"|"active"|"idle"|"returned"|"archived"`), `paid_price_fen` (Int nullable), `source_session_id` (Int nullable), `candidate_id` (String nullable, 单件鉴款入库固定填 `"A"`，PK 填 `"A"|"B"|"C"`), `return_deadline` (String YYYY-MM-DD nullable), `version` (Int default 1), `created_at` (DateTime), `updated_at` (DateTime).
   - 部分唯一索引：`CREATE UNIQUE INDEX uq_session_candidate ON wardrobe_items(user_id, source_session_id, candidate_id) WHERE source_session_id IS NOT NULL;`

5. **`consult_sessions`**：
   - `id` (Int PK), `user_id` (Int), `request_id` (String, 客户端生成 UUID 用于超时找回), `mode` (`"single"|"pk"|"rescue"|"verify_arrival"`), `persona` (`"spicy"|"gentle"`), `title` (String), `cover_image_url` (String), `input_payload_json` (Text), `verdict_card_json` (Text), `verdict_revision` (Int default 1), `decision_status` (String default `"pending"`), `decision_payload_json` (Text nullable), `parent_session_id` (Int nullable), `target_item_id` (Int nullable), `version` (Int default 1), `decided_at` (DateTime nullable), `created_at` (DateTime), `updated_at` (DateTime).
   - 唯一索引：`CREATE UNIQUE INDEX uq_user_request_id ON consult_sessions(user_id, request_id);`

6. **`consult_messages`**：
   - `id` (Int PK), `session_id` (Int FK), `role` (`"user"|"assistant"`), `content` (Text), `image_urls_json` (Text JSON list), `verdict_revision_after` (Int nullable), `created_at` (DateTime).

7. **`saving_records`**：
   - `id` (Int PK), `user_id` (Int), `item_title` (String), `image_url` (String nullable), `amount_fen` (Int nullable), `reason` (String default `""`), `record_type` (`"bacao"|"return"`), `source` (`"decision"|"manual"`), `session_id` (Int nullable), `wardrobe_item_id` (Int nullable), `voided_at` (DateTime nullable), `created_at` (DateTime).
   - 部分唯一索引：
     - `CREATE UNIQUE INDEX uq_bacao_session ON saving_records(user_id, session_id) WHERE record_type = 'bacao' AND session_id IS NOT NULL;`
     - `CREATE UNIQUE INDEX uq_return_session ON saving_records(user_id, session_id) WHERE record_type = 'return' AND session_id IS NOT NULL;`
     - `CREATE UNIQUE INDEX uq_active_return_item ON saving_records(user_id, wardrobe_item_id) WHERE record_type = 'return' AND wardrobe_item_id IS NOT NULL AND voided_at IS NULL;`

8. **`idempotency_records`** & **`multi_crop_drafts`**：
   - `idempotency_records`: `id` (Int PK), `user_id` (Int), `idempotency_key` (String), `request_hash` (String), `status_code` (Int), `response_json` (Text), `created_at` (DateTime)，唯一索引 `(user_id, idempotency_key)`。
   - `multi_crop_drafts`（一图多件拆分草稿防重入库）：`draft_id` (String PK), `analysis_id` (String), `user_id` (Int), `source_image_id` (String), `crop_image_id` (String), `crop_image_url` (String), `bbox_norm_json` (Text), `draft_item_json` (Text), `consumed_at` (DateTime nullable), `created_at` (DateTime)。

### 2.2 事务与幂等铁律 (`decision_service.py`)
1. **绝不把 VLM 推理放进数据库写事务**：VLM 识别与诊断完成后只做短写落盘；所有决策接口 (`POST /api/consult/{session_id}/decision` 与 `POST /api/wardrobe/{item_id}/undo-return`) 均在 `BEGIN IMMEDIATE` 短事务中完成。
2. **乐观锁 + `Idempotency-Key`**：
   - 请求 Header 支持 `Idempotency-Key`：相同 Key + 相同 `request_hash` 直接重放首次成功响应；相同 Key + 不同 Body 返回 `409 IDEMPOTENCY_CONFLICT`。
   - 状态变更采用带 `version == expected_version` 及前置状态约束的原子 `UPDATE`（校验 `rowcount == 1`），不满足返回 `409 ALREADY_DECIDED` 或 `409 VERSION_CONFLICT` 并整体回滚。

---

## 3. 多模态 Agent 契约与 BBox 算法 (`backend/app/services/`)

### 3.1 统一鉴款请求与 `VerdictCard` 响应契约

#### `POST /api/consult/analyze` 请求体 (`extra="forbid"`)：
```json
{
  "request_id": "req_uuid_001",
  "mode": "single",
  "persona": "spicy",
  "candidates": [
    {
      "candidate_id": "A",
      "image_ids": ["img_01", "img_02"],
      "note": "折后199，通勤穿",
      "price_fen": 19900
    }
  ],
  "wardrobe_item_id": null,
  "quick_tags": ["挂拍看值不值", "懒得打理怕吃灰"],
  "note": ""
}
```
- 校验：`single` 必须恰好 1 个 candidate (`candidate_id="A"`, 1~4 张图)；`pk` 必须 2~3 个不同 candidate (`A/B/C`, 每款 1~3 张图)；`rescue` 支持传 `wardrobe_item_id`（优先读取该衣橱单品图）或 1 个 candidate 单图；`verify_arrival` 走专用接口 `POST /api/consult/verify-arrival`（传 `request_id`, `wardrobe_item_id`, `tryon_image_ids` 1~2 张, `persona`, `note`）。

#### `VerdictCard` 标准结构（前后端唯一契约）：
```json
{
  "mode": "single",
  "verdict": "run",
  "one_liner": "模特全靠仰拍夹腰，高腈纶易起球且与你衣橱撞款",
  "dust_prob": 85,
  "detected_price_fen": 29900,
  "evidence_quality": "high",
  "missing_evidence": ["补传尺码表可精确比对肩宽与衣长"],
  "size_advice": {
    "recommended_size": "M",
    "comparison_note": "M码衣长68cm，比你的黄金上衣标尺长10cm，小个子不塞衣角显矮"
  },
  "deception_radar": [
    {
      "dimension": "版型猫腻",
      "risk_level": "high",
      "detail": "重度落肩+粗棒针，日常自然站立上半身显厚重"
    },
    {
      "dimension": "面料洗护",
      "risk_level": "high",
      "detail": "腈纶混纺易起球起静电，机洗易变形"
    }
  ],
  "wardrobe_match": {
    "status": "matched",
    "matched_items": [
      {
        "id": 2,
        "name": "高腰深蓝直筒牛仔裤",
        "image_url": "/uploads/demo/jeans.jpg",
        "category": "bottom",
        "color": "深蓝色",
        "status": "active"
      }
    ],
    "clash_items": [
      {
        "id": 7,
        "name": "米灰粗针开衫",
        "image_url": "/uploads/demo/cardigan.jpg",
        "category": "outer",
        "color": "米灰色",
        "status": "idle"
      }
    ],
    "styling_tips": ["前摆微塞进深蓝高腰直筒牛仔裤拉高腰线，内搭纯白薄T增加层次"]
  },
  "pk_comparison": null,
  "suggested_pitfalls": ["粗棒针落肩毛衣显背厚", "高腈纶混纺毛衣易起球吃灰"]
}
```
- **按 `mode` 严格校验 `verdict` 枚举**：
  - `single`: `"buy" | "caution" | "run"`
  - `pk`: `"buy" | "caution" | "all_run"`（且 `pk_comparison` 必填：`{ "winner_candidate_id": "B" | null, "reason": "...", "candidates": [{ "candidate_id": "A", "verdict": "run", "detected_price_fen": 19900, "fit_comment": "...", "care_comment": "...", "match_comment": "..." }] }`，`all_run` 时 `winner_candidate_id` 必须为 `null`）
  - `verify_arrival`: `"keep" | "return" | "caution"`
  - `rescue`: `"rescue_ok" | "declutter" | "caution"`
- **衣橱匹配四值逻辑（解决空衣橱误报孤品）**：
  - 后端先查询当前用户 `status IN ('active', 'idle')` 的有效衣橱单品：
    - 若有效衣橱总数 `< 2` 或缺少可跨品类搭配的上下装，后端强制兜底将 `wardrobe_match.status` 修正为 `"insufficient_data"`（绝不显示孤品警告！）。
    - 模型只输出 `matched_item_ids: int[]` 与 `clash_item_ids: int[]`，后端严格向数据库查验 `user_id` 归属且 `status IN ('active', 'idle')` 后组装真实缩略图对象，**自动剔除模型幻觉出的不存在/已退货/已归档 ID**！

### 3.2 多轮图文追问契约 (`POST /api/consult/{session_id}/followup`)
- 请求：`{ "expected_version": 1, "content": "折后其实只要99块，还有这张尺码表", "image_ids": ["img_09"] }`
- 响应（删除 `verdict_patch`，统一全量替换或 `null`）：
```json
{
  "session_id": 12,
  "version": 2,
  "reply": "看到尺码表了，M码肩宽40cm其实很贴合你的黄金标尺（39cm），加上折后99元性价比不错，结论从谨慎上调为值得入！",
  "updated_verdict_card": { "...完整新VerdictCard..." },
  "verdict_revision": 2,
  "change_reasons": ["补充尺码表匹配合身", "折后价格性价比提升"]
}
```
- 若会话 `decision_status != "pending"`（用户已完成拔草/购买决策），追问仅做穿搭/洗护文字解答，锁定 `updated_verdict_card = null`，防止篡改已记账历史事实。

### 3.3 一图多件 `BBox` 具名坐标检测与安全裁切 (`POST /api/wardrobe/analyze-multi`)
- **Prompt 强约束**：要求 VLM 返回 `{ "coord_space": "norm1000", "items": [{ "name": "...", "category": "top", "color": "...", "seasons": ["春","秋"], "tags": ["..."], "bbox": {"left": 80, "top": 120, "right": 460, "bottom": 710}, "occluded": false }] }`。明确左上角 `(0,0)`、右下角 `(1000,1000)`，严禁使用无名四元数组。
- **后端坐标归一化与容错 (`image_service.py`)**：
  1. 支持具名 `{left, top, right, bottom}`（默认按 `coord_space="norm1000"` 除以 `1000.0`；若显式声明 `norm1` 或 `px` 按对应基准转换；若出现多解歧义或缺失具名键拒绝静默盲猜）。
  2. 容忍 `[-0.005, 1.005]` 轻微越界并 clamp 到 `[0.0, 1.0]`；拒绝 `left >= right`、`top >= bottom`、`NaN/Inf` 或裁切后宽高 `< 24px` 的无效框。
  3. 裁切时向外扩展 `4%` 柔性边距（clamp 在原图内），生成独立 `crop_image_id` 与 `/uploads/crops/...` 图片，写入 `multi_crop_drafts`。
  4. 若整张图未能提取出任何有效子框，优雅回退返回 1 个整图草稿项并附带 `warnings: ["未能自动拆分多件边界，已保留整图供确认"]`。

### 3.4 决策统一接口与尺码表提取确认接口
1. **`POST /api/consult/{session_id}/decision`**（Pydantic 判别联合 `action`，要求 `Idempotency-Key` Header）：
   - `action="bacao"`: `{ "action": "bacao", "expected_version": 1, "reference_candidate_id": "A", "amount_fen": 19900, "item_title": "...", "confirmed_pitfalls": ["..."] }`
   - `action="buy"`: `{ "action": "buy", "expected_version": 1, "choices": [{ "candidate_id": "A", "status": "pending_verify", "paid_price_fen": 19900, "return_deadline": "2026-12-23" }] }`
   - `action="keep_arrival"`: `{ "action": "keep_arrival", "expected_version": 1, "expected_item_version": 1 }`
   - `action="return_arrival"`: `{ "action": "return_arrival", "expected_version": 1, "expected_item_version": 1, "amount_fen": 19900, "confirmed_pitfalls": ["实物色差大显黑"] }`
   - `action="confirm_rescue"`: `{ "action": "confirm_rescue", "expected_version": 1, "expected_item_version": 1 }`
   - `action="declutter_item"`: `{ "action": "declutter_item", "expected_version": 1, "expected_item_version": 1 }`
2. **`POST /api/wardrobe/{item_id}/undo-return`**（要求 `Idempotency-Key` Header + `expected_item_version`）：将 `returned` 单品恢复为 `active`，将关联有效退货 `SavingRecord.voided_at` 置为当前时间，并将对应终审会话状态置为 `return_undone`。
3. **`POST /api/profile/extract-size-chart`**：只提取返回预览 `{ "target_type": "top", "matched_size": "M", "unit": "cm", "values": {"shoulder": 39, "bust": 96, "length": 58, "sleeve": null}, "warnings": [...] }`，**不直接覆盖数据库**！用户在前端弹窗点“确认采用”后调用 `PUT /api/profile` 合并非空字段（`null` 字段绝不覆盖已有标杆值）。

### 3.5 真实模型错误边界与高拟真演示模式 (`mock_agent.py`)
- `AsyncOpenAI(api_key=..., base_url=..., timeout=35.0, max_retries=0)`：禁止多层叠加自动重试。所有本机图片读取后转为 `data:image/jpeg;base64,...` 发送。若模型返回非法 JSON，允许最多 1 次轻量 JSON 修复请求；仍失败则返回 `502 INVALID_MODEL_OUTPUT`（统一错误体 `{"error": {"code": "...", "message": "...", "retryable": true, "request_id": "..."}}`），**真实 Key 模式下严禁静默伪造假诊断卡**。
- **开箱即用真实买家演示模式（v2.1 实拍图与真实案例升级）**：当 `MOCK_LLM=true`（默认在未填 `LLM_API_KEY` 时启用，且 `/api/health` 明确返回 `"demo_mode": true`）时：
  - `SEED_DEMO_DATA=true` 在首次空库启动时，幂等拷贝 `backend/app/seed_assets/` 内置的 **14 张 CC0 真实高清衣物实拍照片**（灰度信息熵 ≥ 4.0 bit，无重复哈希，无 EXIF 隐私信息）至 `uploads/demo/`，初始化真实通勤买家「林小满（163cm/53kg，梨形+溜肩，懒打理）」档案、**9 件衣橱单品**（日常在库 8 件：5 件 `active` 常穿主力、2 件 `idle` 吃灰闲置、1 件关联 PK 胜出款 B 的 `pending_verify` 待收货核验；外加 1 件关联终审退货的 `returned` 连衣裙）、**4 个完整真实参谋会话**（单件拔草、三款外套 PK、7天无理由到货退货终审、待决策吃灰花衬衫盘活）、**5 条避雷规则**（4 启 1 关，严格遵循“毒舌对衣不对人”）及 **2 条决策关联省钱记录**（拔草 32900 分 + 退货 26800 分 = 合计 `59700` 分）。
  - `mock_agent.py` 动态读取数据库真实衣橱单品、身材痛点与避雷本，结合服装品类关键词生成专业买手诊断卡、PK 表、终审对比、三件平铺合照真实 `BBox` 裁切与追问更新，同时完整保留所有测试触发词（`__mock_all_run__`、`__mock_orphan__`、`__mock_timeout__` 等）保障自动化回归测试。

---

## 4. 原生微信小程序工程规范 (`miniprogram/`)

1. **零构建依赖**：纯原生微信小程序（`WXML` + `WXSS` + `JS`），配置合法 `project.config.json` 与 `sitemap.json`，微信开发者工具打开 `miniprogram` 目录即可直接编译预览（开启“不校验合法域名”连本地 `http://127.0.0.1:8000`）。
2. **统一网络与图片层 (`utils/api.js`)**：
   - 集中配置 `BASE_URL`，所有后端图片路径统一经过 `resolveImageUrl(path)` 转换为 `display_image_url`。
   - `wx.uploadFile` 封装：并发上限控制在 `3`，严格执行 `JSON.parse(res.data)` 并校验 `statusCode >= 200 && statusCode < 300`，支持单张失败独立重试。
   - 分析接口 `timeout: 60000`；若前端等待超时或切后台中断，支持通过 `GET /api/consult/by-request/{request_id}` 恢复已完成会话。
3. **三大 Tab 页面与跨页面协同 (`app.js` + `pages/*`)**：
   - `app.globalData` 维护 `{ consultIntent: null, wardrobeDirty: false, profileDirty: false, sessionsDirty: false, demoMode: false }`。
   - **Tab 1 `pages/consult/index`**：
     - 顶部双人格切换胶囊（`🌶️ 毒舌买手` / `🌿 温和搭配`）+ 演示模式轻提示条 + `📜 历史记录` 弹层。
     - `single`、`pk`、`rescue` 三种模式拥有**各自独立的上传表单草稿 `drafts.{single, pk, rescue}`**，切换模式或从衣橱跨 Tab 跳过来盘活单品（在 `onShow` 中消费 `app.globalData.consultIntent`）绝不清空其他模式已选好的图片！
     - 分阶段诚实 Loading 组件（上传进度 `2/4` → 识别版型与面料 → 比对黄金尺码与衣橱单品）。
     - 复用 `components/verdict-card` 展示完整诊断卡 + 多轮图文追问流（卡片被追问刷新时展示 `💡 已根据补充信息更新结论` 横幅）+ 底部决策闭环弹窗（拔草省钱记账 / PK 多选入库）。
   - **Tab 2 `pages/wardrobe/index`**：
     - 状态筛选（`全部` / `🔥常穿主力` / `🕸️吃灰闲置` / `📦待收货核验` / `已退货与归档`）+ 品类筛选。
     - `+ 录衣服` 支持 **单件识别预览入库** 与 **一图多件自动 BBox 裁切预览勾选批量入库**（展示裁切缩略图、修改名称/状态、勾选确认入库）。
     - 单品详情弹窗：`pending_verify` 单品显示退货截止倒计时与 **`📸 到货试穿 · 7天无理由终审`** 流程；`idle` 单品显示 **`✨ 帮我盘活这件衣服`**；`returned` 单品显示 **`↩️ 撤销退货（恢复为主力）`**。
   - **Tab 3 `pages/profile/index`**：
     - 顶部 **💰 拔草省钱小账本**（总计 + 「买前拔草避免支出」+「退货预计止损」双指标 + 明细展开 + 手动记一笔 / 作废删除）。
     - **🧍 身材痛点与日常习惯多选胶囊** + 显式「保存档案」按钮。
     - **📏 黄金标杆尺码**（上衣/下装数值编辑 + **`📸 传历史合身尺码表截图提取`** → 预览对比确认弹窗 → 安全合并保存）。
     - **⚡ 我的专属避雷本**（启用开关、手动添加、删除）。

---

## 5. 目录结构与自动化验收要求

```text
wardrobe-agent/
├── MASTER_PLAN.md
├── README.md                    # 完整本地启动、环境变量配置与微信开发者工具导入指南
├── backend/
│   ├── requirements.txt
│   ├── .env.example
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── database.py
│   │   ├── models.py
│   │   ├── deps.py              # get_current_user_id, DB session
│   │   ├── errors.py            # 统一错误码与异常处理器
│   │   ├── seed.py              # Pillow 生成演示服装卡片与种子数据初始化
│   │   ├── schemas/
│   │   │   ├── common.py
│   │   │   ├── profile.py
│   │   │   ├── wardrobe.py
│   │   │   └── consult.py
│   │   ├── services/
│   │   │   ├── image_service.py # EXIF 校正、安全校验、BBox 归一化与裁切
│   │   │   ├── llm_agent.py     # OpenAI 兼容多模态调用、Prompt 编排、JSON 修复与衣橱 ID 校验
│   │   │   ├── mock_agent.py    # 上下文感知确定性演示引擎
│   │   │   ├── consult_service.py
│   │   │   └── decision_service.py # BEGIN IMMEDIATE 幂等状态机与 undo-return
│   │   └── routers/
│   │       ├── health.py
│   │       ├── upload.py
│   │       ├── profile.py
│   │       ├── wardrobe.py
│   │       └── consult.py
│   └── tests/                   # Pytest 自动化验收测试套件
│       └── test_acceptance.py
└── miniprogram/
    ├── app.js
    ├── app.json
    ├── app.wxss
    ├── project.config.json
    ├── sitemap.json
    ├── utils/
    │   ├── config.js
    │   └── api.js
    ├── components/
    │   └── verdict-card/
    │       ├── index.js
    │       ├── index.json
    │       ├── index.wxml
    │       └── index.wxss
    └── pages/
        ├── consult/
        │   ├── index.js / index.json / index.wxml / index.wxss
        ├── wardrobe/
        │   ├── index.js / index.json / index.wxml / index.wxss
        └── profile/
            ├── index.js / index.json / index.wxml / index.wxss
```

### 必须通过的自动化测试清单 (`pytest backend/tests/`)
1. **幂等与并发防重**：同一 `Idempotency-Key` 连续提交拔草 10 次仅生成 1 条账本记录；同一会话先拔草再入库返回 `409 ALREADY_DECIDED`。
2. **PK 多选独立生命周期**：PK 同时买 A (`active`) 和 B (`pending_verify`) 生成两件独立单品；对 B 执行到货终审退货后 A 仍为 `active`、B 变为 `returned` 且账本增加退货止损；对 B 执行 `undo-return` 后 B 恢复 `active`、退货账单作废、原终审会话锁定为 `return_undone`。
3. **避雷本保护**：用户手动关闭 (`is_active=false`) 的避雷规则在后续拔草再次命中时不自动开启。
4. **空衣橱与幻觉清洗**：空衣橱用户鉴款 `wardrobe_match.status == "insufficient_data"`；模型返回不存在或他人的衣橱 ID 被自动清洗过滤。
5. **图片 EXIF 与 BBox 裁切**：带 EXIF Orientation=6 的图片上传摆正后尺寸正确；具名 `BBox` 正确裁切生成草稿且同一 `draft_id` 不可重复确认入库；非法反向框被拒绝且全部无效时优雅降级整图。
6. **多轮追问与版本锁**：解释性追问不改诊断卡；补充尺码表触发 `updated_verdict_card` 时 `verdict_revision` 递增；携带过期 `expected_version` 的请求返回 `409 VERSION_CONFLICT`。
7. **标杆尺码安全合并**：提取结果中为 `null` 的维度在保存时不覆盖原有非空标杆尺寸。
8. **用户逻辑隔离**：`X-User-Id: 2` 无法读取、修改或终审 `X-User-Id: 1` 的图片、单品与会话。
