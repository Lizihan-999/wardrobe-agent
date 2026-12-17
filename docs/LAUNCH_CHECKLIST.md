# 买前拔草 — 生产上线验收与运维手册

> 更新时间：2026-12-16  
> 本文档区分 **本机离线/隔离环境已验证项** 与 **需真实凭据和微信真机环境完成的验收项**；不虚构未执行的真实多模态模型得分或真机体验版结果。

---

## 一、本机已实现的上线能力与离线验证项

1. **100 组多模态评测集与三档模型对照脚本（P0-01）**
   - 评测集：`docs/evals/wardrobe-eval-cases.json`（覆盖单件截图 20、清晰尺码表 15、模糊尺码表 10、多款 PK 15、已有衣橱防幻觉 15、空衣橱冷启动 5、到货实拍复核 10、历史偏好记忆 10）。
   - 执行脚本：`backend/app/eval_suite.py`（使用 Pillow 生成无 PII、无地址、无人脸的评测合成图）。
   - 离线结构与护栏验收：`python -B -m app.eval_suite --mode offline` 验证 8 项放行指标（清晰尺码表准确率、结构化率、衣橱幻觉展示次数=0、PK 混淆=0、空衣橱误判=0、缺证据提示率、P95 延迟）。

2. **成本控制与 80% 预算预警（P0-03）**
   - `backend/.env.beta.example` 默认调整为首轮邀请制推荐参数：`MAX_MEMBERS=10`、`DAILY_CALLS_PER_USER=5`、`MONTHLY_BUDGET_YUAN=50`、`BUDGET_WARN_RATIO=0.8`。
   - `backend/app/services/metering.py` 新增单次模型调用耗时（`latency_ms`）、异常码（`error_code`）及 80% 月预算阈值日志 + 可选 Webhook 预警（`ALERT_WEBHOOK_URL`）。
   - `backend/app/report.py` 在保持原有月结账字段完全兼容的基础上，新增 `observability`（P50/P95 延迟、失败率、结构化错误数、单次实测均价与 10 人/30 人月成本预测）和 `app_feedback_count`。

3. **Agent 记忆与标准 MCP 能力升级**
   - **购物情景记忆**：`backend/app/services/llm_agent.py` `_context` 自动注入 `"历史决策摘要"`（累计拔草/入手/到货退货次数、累计省钱、近期退货教训）。
   - **标准 MCP Server**：`backend/app/mcp_server.py` 暴露 `POST /api/mcp` HTTP JSON-RPC 2.0 与 `--stdio` 模式，提供 `wardrobe_list_items`、`wardrobe_get_pitfalls`、`wardrobe_get_profile_benchmarks`、`wardrobe_decision_memory`、`wardrobe_budget_status` 工具。

4. **合规、隐私导出与 AI 生成内容标识**
   - 后端新增 `GET /api/account/export`（个人数据导出 JSON）、`POST /api/account/feedback`（意见反馈）、账号注销同步清理 `app_feedback`。
   - 小程序个人页（`miniprogram/pages/profile`）补齐“导出个人数据”和“意见与问题反馈”入口；鉴款页多轮追问区与尺码表预览弹窗补充 `🤖 AI 生成...` 显式标识。

5. **容器化、预检与发版打包**
   - 新增 `deploy/Dockerfile`、`deploy/docker-compose.beta.yml`（强制 `--workers 1`，保护 SQLite 写锁与内存信号量）、`backend/app/preflight.py` 和 `deploy/package_release.py`。

---

## 二、真实模型与微信真机上线前必须完成的验收

1. **三档真实多模态模型对比（产生真实模型费用）**
```powershell
cd C:\Users\lzh\.gemini\antigravity\scratch\wardrobe-agent\backend
# 先配置好真实 APP_ENV=beta / LLM_API_KEY / LLM_BASE_URL
python -B -m app.eval_suite --mode live --send --models qwen-vl-plus,qwen2.5-vl-7b-instruct,qwen-vl-max --limit 20
```
按实测单次成本、`clear_size_chart_accuracy >= 95%`、`structured_output_rate >= 98%` 与 `p95 <= 15s` 选定最终模型并填入 `backend/.env.beta`。

2. **单机生产 / 内测预检与加密备份演练**
```powershell
python -B -m app.preflight
# 停服后定时异机备份验证：
python -B -m app.backup backup /var/lib/wardrobe /mnt/backup/wardrobe-latest.wdb
```

3. **微信小程序真机体验版验证**
- 运行 `python deploy/build_beta.py https://your-domain.example.com ../dist_mp --appid wx...` 生成体验版目录。
- 在微信公众平台配置 `request` / `uploadFile` / `downloadFile` 合法域名、备案号、服务类目及《用户隐私保护指引》。
- 使用 2 台不同测试机账号真机走通：邀请码登录 -> 上传商品截图鉴款 -> 追问 -> 留退/撤销 -> 数据导出 -> 意见反馈 -> 账号注销数据清理。

---

## 三、R1–R5 架构升级、多轮反驳收敛与五组消融实验验收记录

### 1. 自适应多模态上下文 + 云/端协同 RAG 管线（R1–R2）
- **衣橱 SQL 结构化保底与全量偏好**：遵循 5～30 人内测数据规模规律，对 `<80` 件衣橱单品采用完整紧凑投影 `[id, name, category, color, seasons, tags, care_note, status]`，仅 `>80` 件按品类互补与查重优先级分层，避免正文/向量检索截断引发误判 `orphan` 或漏检重复购买（`backend/app/services/context_builder.py`）；所有有效 `PitfallRule` 与精确 SQL 聚合决策摘要全量注入。
- **追问视觉门控与领域 RAG**（`backend/app/services/rag_pipeline.py`、`backend/app/knowledge/*.md`）：仅在视觉相关性追问时附带历史截图（节省多模态 Token）；围绕历史决策/消息、`PitfallRule` 与面料/版型/避雷知识库实施子句级路由 + 稀疏 Char N-gram TF-IDF/BM25 + RRF + 本地/DashScope 重排，缺 `DASHSCOPE_API_KEY` 在显式云模式返回 `402 AI_KEY_REQUIRED`。

### 2. 7 模式 Skills 与只读加固 MCP Server（R3）
- 新增 `backend/app/skills/` 下 7 套渐进式技能（`single-item-verdict`、`multi-item-pk`、`arrival-verification`、`wardrobe-rescue`、`size-chart-fit`、`multi-item-flatlay`、`consult-followup`）与 [skill_registry.py](file:///C:/Users/lzh/.gemini/antigravity/scratch/wardrobe-agent/backend/app/services/skill_registry.py)。
- [mcp_server.py](file:///C:/Users/lzh/.gemini/antigravity/scratch/wardrobe-agent/backend/app/mcp_server.py) 强制 JSON-RPC 2.0 参数校验（`-32602`）、只读工具隔离、用户级历史检索（`wardrobe_search_history`）、执行轨迹审计（`wardrobe_get_session_trace`）与预算脱敏。

### 3. 五组消融实验（60 场景）与端到端业务仿真
- `python -B -m app.eval_ablation --mode offline`（`api_calls: 0`，60 分层场景）：
  - **E 组（自适应多模态架构）**：任务成功率 `98.33%`（vs A `71.67%`、B `63.33%`、C `56.67%`、D `83.33%`）、个性化准确率 `98.33%`、约束违反率 `0%`、过期/撤销记忆误用率 `0%`、平均总 Token `4976.2`（S4 零 RAG 跳过率 `100%`）。
- `pytest tests/test_business_flow_sim.py` 在隔离 `APP_ENV=beta` 中走通登录 -> 15 件衣橱初始化 -> `analyze -> buy -> verify_arrival -> return_arrival -> undo_return -> re-consult` 与 `/api/mcp` 真实链路。
- 多轮反驳收敛记录见 [architecture-debates/](file:///C:/Users/lzh/.gemini/antigravity/scratch/wardrobe-agent/docs/architecture-debates/01_rag_pipeline_debate.md)（`01`～`04`）。

