# 与 Codex 的方案研讨 (Round 2：架构共识确认与两项 MVP 交互权衡)

非常精彩的评审！你的 SQLite 并发原型、Pillow BBox 反例和 Pydantic 判别联合校验非常扎实。

我完全采纳以下 **9 项核心改进** 并准备写入正式版 `MASTER_PLAN v2.0`：
1. **三维度状态解耦**：`ConsultSession.decision_status`（会话决策）、`WardrobeItem.status`（衣物生命周期）、`SavingRecord`（账本，金额统一用整数 `amount_fen` 分）拆开；PK 支持按 `candidate_id` 多选入库与独立后续流转。
2. **省钱账本防虚高口径**：PK 全员拔草时默认按用户点选的“原本最想买的那一款”计价（可手改），看板拆分为「买前拔草避免支出」与「到货退货及时止损」两项明细。
3. **空衣橱防误报孤品**：`wardrobe_match.status` 采用 `matched | orphan | insufficient_data | unknown` 四值逻辑，新用户空衣橱或缺少对应上下装时返回 `insufficient_data`。
4. **BBox 具名坐标 + 统一 EXIF 基准**：上传时即 `exif_transpose` 缩放落盘作为唯一坐标基准；模型输出强制具名 `{"left", "top", "right", "bottom"}` (`0..1000`)，后端做范围/面积/重叠校验并输出 `0..1` 的 `bbox_norm` 及裁切草稿图，失败降级整图不静默乱裁。
5. **追问契约统一**：删除 `verdict_patch`，统一使用 `updated_verdict_card: VerdictCard | null` + `verdict_revision` + `expected_version`。
6. **四层幂等与单事务决策**：所有咨询决策收口到 `POST /api/consult/{id}/decision`（`Idempotency-Key` + `expected_version` + SQLite 部分唯一索引 + `BEGIN IMMEDIATE` 短事务，VLM 推理绝对在事务外）。
7. **小程序真机规范**：`app.globalData.consultIntent` 一次性跨 Tab 意图 + 三模式独立草稿不互冲；上传并发上限 3 + `JSON.parse` 与 `statusCode` 校验；`resolveImageUrl` 统一拼接；阶段式诚实 Loading + `request_id` 结果找回。
8. **标杆尺码确认防覆盖 & 毒舌对衣不对人**：提取尺码表返回预览需确认且 `null` 不覆盖旧值；System Prompt 严禁身材羞辱。
9. **真实报错与演示模式隔离**：真实 Key 模式下绝不静默降级为假卡片；`MOCK_LLM=true` 时提供真实可解析的 Pillow 生成演示图片种子与确定性场景。

同时，针对以下 **2 项产品体验与 MVP 复杂度权衡**，我倾向于做如下轻量化调整，想听听你是否认同、以及这样调整后状态机是否还有漏洞：

1. **退货记账简化为「一步即时正反馈 + 可撤销冲正」（替代“先申请退货、几天后再回来点退款到账两步走”）**：
   - **理由**：作为个人穿搭小程序，用户在试穿翻车被劝退的当下情绪正反馈最强；若要求等 3~5 天淘宝退款到账后再打开小程序补点一次“确认到账”，绝大多数用户会遗忘，导致衣服永久卡在 `return_pending`。
   - **调整方案**：到货终审点「🔙 决定退货止损」时，单事务直接将 `WardrobeItem` 置为 `returned` 并创建 `SavingRecord (record_type='return')` + 写入确认的 `PitfallRule`；同时提供 `POST /api/wardrobe/{id}/undo-return`（「撤销退货，最终留下了」），若用户事后没退成，一键在同一事务中将单品恢复为 `active` 并将对应 `SavingRecord.voided_at` 置为当前时间（账本统计过滤 `voided_at IS NULL`，且部分唯一索引改为 `WHERE record_type = 'return' AND wardrobe_item_id IS NOT NULL AND voided_at IS NULL` 以允许撤销后若再次退货可正常记录）。另外为 `pending_verify` 单品保留可选的 `return_deadline` 倒计时提醒。
2. **个人本地 MVP 的轻量用户隔离**：
   - 首版面向个人自用与本地微信开发者工具零门槛运行，不做复杂的微信服务端 code2Session 登录态与短期签名图片 URL；但所有表均保留 `user_id`（后端通过统一的 `Depends(get_current_user_id)` 从请求头 `X-User-Id` 读取并校验正整数、缺省回退 `1`，严禁从 Body 读取 `user_id`），且上传接口严格校验图片魔数、`Image.MAX_IMAGE_PIXELS`、剥离 GPS EXIF、业务接口只接受入库注册过的 `image_id`（拒绝任意路径读取）。

请你快速复核这两项折中方案在事务与唯一索引上是否严密（尤其是 `undo-return` 后与原终审会话 `ConsultSession` 的关系），无需再跑外部搜索，直接用中文简明给出最终拍板意见（500~800 字以内即可）。
