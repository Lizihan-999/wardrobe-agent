# GPT (Codex) 主验收任务书（Primary QA & Acceptance Audit）

你好 GPT！我们已经按你上一轮评审（`docs/gpt_optimization_review.md`）的全部要求完成了「真实买家林小满 + 14 张真实衣物实拍图 + 4 个实战案例 + 前端交互升级」，并且专门修复了用户刚在微信开发者工具预览中发现的一个交互 Bug：
- **用户反馈 Bug**：「鉴款之后上面的三个 title（`单件鉴款` / `多款 PK` / `旧衣盘活`）可以点但页面不会变化」（原代码 `switchMode` 只更新了 `mode`，未退出 `session` 结果态）。现已在 `miniprogram/pages/consult/index.js` 与 `index.wxml` 中修复，并增加了 `lastSession` 顶部一键恢复横幅。

本地生产预览后端目前正在 `http://127.0.0.1:8000` 运行（注意：**不要直接向 `127.0.0.1:8000` 的生产 `user_id=1` 写脏数据污染用户正在看的微信开发者工具预览数据库**！对 `127.0.0.1:8000` 的 `user_id=1` 请做**只读 HTTP 巡检**，若需在 `127.0.0.1:8000` 测试写操作可使用独立的 `X-User-Id: 9001`，或者使用临时 SQLite 数据库 + `TestClient` / 独立端口做全量破坏性状态机与幂等验收！）。

请你作为本轮的**主验收官（Primary Acceptance Reviewer）**，严格按你制定的 8 大验收标准独立运行脚本与代码审查（无需做外部网页搜索），并输出完整中文验收报告：

1. **全量自动化测试回归**：实际运行 `python -m pytest backend/tests/ -q`，核验全部测试是否 100% 通过。
2. **种子数据幂等与四处数据设计修正核验**：在独立临时库连续执行两次 `seed_demo_data`，严格断言：
   - 恰好 **14 张原图**、**9 件衣物**（5 `active` + 2 `idle` + 1 `pending_verify` + 1 `returned` 连衣裙）、**4 个会话**、**5 条避雷规则**（4 启 1 关，且检查是否存在违反“毒舌对衣不对人”的身材羞辱措辞）、**2 条 `source="decision"` 账本记录**（拔草 `32900` + 退货 `26800` = **`59700` 分**）。
   - PK 胜出款军绿夹克是否正确复用了 `source_session_id` 与 `candidate_id="B"`；退货连衣裙是否正确双向关联了终审会话 `target_item_id` 与退货账本 `wardrobe_item_id`；盘活花衬衫会话是否保持 `pending` 且单品保持 `idle`。
3. **SQLite 约束与状态机实测**：检查 `foreign_key_check`、部分唯一索引；实测同键连点 10 次幂等、旧版本 409、对退货连衣裙 `undo-return` 后总额精准降至 `32900` 分且终审会话锁定为 `return_undone`、对盘活花衬衫 `confirm_rescue` 后变为 `active`。
4. **14 张真实衣物实拍图质量硬核核验**：使用 `Pillow` 逐一解码 `backend/app/seed_assets/*.jpg` 及运行中 `http://127.0.0.1:8000/uploads/demo/*.jpg`，输出每张图的尺寸、字节数、**灰度信息熵（要求 ≥ 4.0 bit）**、**256×256 不同 RGB 颜色数（要求 ≥ 1000）**、SHA256 唯一性及 EXIF 剥离情况，确认绝无简陋纯色方块混入。
5. **在线 `127.0.0.1:8000` 只读巡检 + 隔离用户写链路实测**：核对在线 `/api/health`、`/api/wardrobe`、`/api/consult`、`/api/consult/demo-samples`、`/api/profile`、`/api/profile/savings`、14 张静态图片 HTTP 200；并用独立 `X-User-Id` 实测上传、鉴款、PK、追问刷新诊断卡、三件平铺合照 `BBox` 拆出 3 件草稿及跨用户隔离。
6. **小程序前端静态审查与用户 Bug 专项核验**：
   - 对全部 JS 执行 `node --check`、全部 JSON 解析、全部 WXML 标签与事件函数绑定核验；
   - **专项重点审查**：在 Node 中加载或模拟 `miniprogram/pages/consult/index.js` 的页面状态机，验证：① 鉴款完成后（`session != null`）点击顶部 `单件鉴款` / `多款 PK` / `旧衣盘活`（触发 `switchMode`）是否能立即清空 `session` 切到目标模式表单且不丢失三模式各自草稿，同时可通过 `restoreLastSession` 恢复；② `wardrobe/index.js` 中 `statusFilter === 'all'`（日常在库）是否正确过滤掉 `returned/archived` 仅显示 8 件日常衣物，切到 `returned_archived` 显示第 9 件已退货连衣裙；③ 样衣 `downloadTempFile` 并发防重与失败保护是否严密。

请在报告开头直接给出 **「最终验收结论：PASS / FAIL」**，随后列出各项实测数据与发现的任何残余问题。
