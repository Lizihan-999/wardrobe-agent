# 与 Codex 的架构与产品方案研讨议题 (Round 1)

你好 Codex！我正在设计一个「买前拔草 & 防吃灰买手 Agent」原生微信小程序 + Python FastAPI 全栈项目。完整初版总方案已写在当前目录的 `MASTER_PLAN.md` 中。
在我们定稿并交给 Claude Opus 编写全量代码之前，请你作为资深全栈架构师与 AI 产品专家，仔细审阅 `MASTER_PLAN.md`，针对以下 4 个核心问题给出犀利、具体、可落地的评审意见与改进方案（请使用中文回复）：

1. **业务闭环与状态机一致性（防脏数据/重复操作）**：
   - 审查「买前鉴款/PK → 决策（拔草 / 待收货核验 / 直接入衣橱）→ 到货试穿终审（留下转主力 / 退货止损记账）→ 吃灰旧衣盘活」全链路。
   - 当同一个 `ConsultSession` 被重复点击“拔草”或“入库”，或者 `pending_verify` 的衣服在终审后选择“退货止损”时，`consult_sessions`、`wardrobe_items`、`saving_records`、`pitfall_rules` 四张表之间的状态流转与幂等性该如何精确设计？

2. **多模态 VLM 兼容性与「一图多件 BBox 裁切」鲁棒性**：
   - 系统使用通用 OpenAI 兼容接口（用户可能接入 Qwen-VL、豆包视觉、Gemini 或 GPT-4o）。不同模型对于 `bbox` 输出习惯不同（`[xmin, ymin, xmax, ymax]` vs `[ymin, xmin, ymax, xmax]`，以及 `0~1000` 归一化 vs `0~1` 浮点 vs 原图像素坐标）。请给出最稳妥的 Prompt 约束写法 + 后端 `Pillow` 坐标自适应归一化校验算法。
   - 多轮图文追问（比如用户在诊断卡下方补传了一张尺码表或修改了预算）时，如何决定是“仅回复追问文本”还是“同时刷新顶部的 `verdict_card`”？JSON 契约怎么设计最干净？

3. **微信小程序真机/模拟器工程坑点排查**：
   - 多图 VLM 推理通常需要 8~25 秒，微信小程序 `wx.request` 默认超时、Loading 阶段反馈、静态图片 URL 拼接（后端存相对路径 `/uploads/...` vs 前端展示完整 `BASE_URL + path`）、大图压缩、表单与页面跨 Tab 状态同步（例如在 Tab 2 点“帮我盘活这件衣服”跳转到 Tab 1 `wx.switchTab` 不能带 URL query 参数的经典大坑！）有哪些必须写死在方案里的规范？

4. **面向 Claude Opus 编码实现的契约补全建议**：
   - 为了让后续负责写代码的 Claude Opus 一次性做到前后端字段 100% 对齐、无悬空引用，你认为 `MASTER_PLAN.md` 里还需要明确敲定哪些具体的 JSON Schema 字段定义、边界兜底或初始化种子数据？

请直接指出初版方案的漏洞并给出具体修改建议。
