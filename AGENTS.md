# 买前拔草（Wardrobe Agent）工程与 Agent 架构红线规范

## 1. 三大产品与领域铁律（严禁妥协）

1. **只评衣服不评身材（Zero Body-Shaming）**：
   - 所有系统提示词、Skill SOP、诊断卡（`one_liner`、`deception_radar`、`size_advice`）只能客观评价服装剪裁、面料、版型与用户诉求的匹配度，严禁出现任何羞辱身材、外貌或年龄的表述。
2. **衣橱搭配诚实门禁（No Fake Matching）**：
   - 当有效衣橱单品（`status in ('active', 'idle')`）不足 2 件，或缺少上下装跨品类闭环时，`wardrobe_match.status` 必须强制降级为 `insufficient_data`，严禁模型虚构搭配或编造不存在的衣橱数字 ID（所有 `matched_item_ids` / `clash_item_ids` 必须经后端白名单清洗）。
   - 旧衣盘活（`rescue`）搭配建议优先复用 `active` 常穿主力单品，不得诱导继续盲目新买凑套。
3. **感知与算术解耦 + 证据诚实（Perception-Compute Separation）**：
   - 多模态模型仅负责提取图片/备注中可见的原始厘米数（`detected_measurements_cm`）与版型几何标签（`candidate_meta.*.tags`）；与用户黄金标杆的正负差值统一由后端 Python `calibrate_size_advice` 确定性核算，严禁把反号心算结果直接吐给前端。
   - 图片不清、缺尺码表或无标价时必须如实填入 `missing_evidence` 并将未确认字段置 `null`。

## 2. 账本、并发与数据隔离红线

1. **金额全链路整数分（Integer `fen` Only）**：
   - 数据库、后端接口与请求校验一律使用非负整数 `amount_fen` / `price_fen`，杜绝浮点舍入误差。
   - 多款 PK（`mode="pk"`）拔草省钱入账仅按用户选定的单款参考候选（`reference_candidate_id`）计入一笔，严禁将 A+B+C 候选金额累加虚增省钱账本；撤销退货（`return_undone`）与作废记录（`voided_at IS NOT NULL`）必须从省钱总额与退货教训中严格剔除。
2. **并发幂等与乐观锁（Concurrency & Idempotency）**：
   - 鉴款与到货终审必须走 `(user_id, request_id)` 预占合并锁（同载荷并发合并为单次 VLM 调用，异载荷并发立即返回 `409 IDEMPOTENCY_CONFLICT`）。
   - 多轮追问（`followup`）严禁在外部 VLM 调用前挂起未提交写事务，必须通过 `WHERE version = expected_version` 原子条件更新防并发覆盖；决策动作（`execute_decision`）走 `BEGIN IMMEDIATE` + `Idempotency-Key` 强一致事务。
3. **跨租户与图片隐私隔离**：
   - 任何图片读取（`/uploads/...`、`_photo`）、会话查询、MCP 工具（`wardrobe_get_session_trace`、`wardrobe_budget_status`）均必须绑定鉴权 `user_id`，内测模式禁止信任客户端传入的 `X-User-Id`。
4. **身材周期时效隔离（Temporal Sizing Guard）**：
   - 仅当 `weight_kg`、`top_benchmark` 或 `bottom_benchmark` 发生实质数值变更时更新 `UserProfile.sizing_updated_at`（切换语气 `default_persona`、肤色等无关属性严禁误触发）；构建上下文时自动过滤 `sizing_updated_at` 之前的纯尺码类旧退货教训，同时完整保留面料/色差/起球类常青教训。

## 3. 接口契约与评测防作弊门禁

- **OpenAPI 零漂移**：修改任何挂载在 FastAPI 路由上的请求/响应 Schema 后，必须确保与 `backend/openapi.json` 及小程序前端字段契约一致；模型内部提取字段（如 `detected_measurements_cm`）保持在 `llm_agent.Card` 内部消化。
- **双模评测诚实汇报**：
  - `python -m pytest` 与 `python tests/eval_multimodal_golden.py --offline`（`api_calls=0`）仅声明为**离线管线与确定性校准契约检验**，绝不冒充真实多模态端到端识别准确率；
  - 任何成本/拒答/安全门禁必须同时锁定可回答样本的任务完成率底线（`answerable_pass_rate >= 0.90`），严禁靠全量拒答刷零违规率；无 `LLM_API_KEY` 或未显式传 `--live --send` 时绝不静默发起付费外网调用。
