# Proposal 03 Debate Record: Skills Architecture & Resilient MCP Bridge/Server

## [Round 1: Proposal Summary]

Proposal 03 (`proposals/03_skills_mcp_proposal.md`) adapts patterns from `SunntoCoach` (`agent_service/skills/*/SKILL.md`, `scenarios/intent.py`, `integrations/resilient_mcp.py`, `coach/agent.py`) into both target repositories:

1. **Skills & Progressive Activation (`D:\todo-app\` & `wardrobe-agent`)**:
   - `D:\todo-app\`: Externalizes SOPs to `backend/skills/<id>/SKILL.md` (4 existing + 2 new: `blocker-diagnosis-coach`, `memory-constraint-curator`), keeps `listSkillCatalog()` returning 4 by default for test compatibility, adds score-based `matchSkillByIntent()`, and proposes latching `activeSkills` in `runAgent` / `runChatGraph` via `activate_skill`.
   - `wardrobe-agent`: Introduces `backend/app/skills/<id>/SKILL.md` + `skill_registry.py` with 5 modular skills (`single-item-verdict`, `multi-item-pk`, `arrival-verification`, `wardrobe-rescue`, `size-chart-fit`) and `required_context` gating in `llm_agent.py` & `context_builder.py`.
2. **Resilient MCP Bridge (`D:\todo-app\backend\src\agent\mcp-bridge.ts`)**:
   - Adds `_lastGoodTools` cache, `getMcpDegradedStatus()` (`_DEGRADED` registry), 3-failure / 30s cooldown circuit breaker, `readOnly`/`allowWrite` tool-prefix filtering, cached `inputSchema` validation, and preserves `isAllowedMcpUrl` + `DATA_FENCE`.
3. **Hardened MCP Servers (`todo-app/backend/src/mcp/server.ts` & `wardrobe-agent/backend/app/mcp_server.py`)**:
   - Adds strict parameter validation, `ctx.userId`/`uid` isolation, read-only guards, execution trace tools (`todo_get_execution_trace`, `wardrobe_get_session_trace`), raw evidence/history RAG tools (`todo_recall_raw_evidence`, `wardrobe_search_history`), constraint upsert (`todo_upsert_constraint`), and MCP `resources/*` & `prompts/*`.

---

## [Round 1: Critic Refutations]

### C1 [Critical] — `todo-app` Skill Registry Split, Dead New Skills, Non-Existent Tool Names, & Vercel `SKILL.md` Bundling Failure
- **Evidence**:
  - `D:\todo-app\backend\tests\mcp-skills-memory.test.ts:40-41` (`assert.equal(catalog.length, 4)`)
  - `D:\todo-app\backend\src\agent\tools.ts:377,394` (`activate_skill` schema and error message call `listSkillCatalog()`)
  - `D:\todo-app\backend\src\mcp\server.ts:324` (`prompts/list` calls `listSkillCatalog()`)
  - `D:\todo-app\backend\src\agent\tools.ts:449-458` (`AGENT_TOOLS` list)
  - `D:\todo-app\backend\src\chat\graph.ts:33-46,195` (`ChatState` and `modelCall`)
  - `D:\todo-app\vercel.json:7-14` (`root: "backend"`, `entrypoint: "src/app.ts"`)
- **Concrete Counterexamples**:
  1. **Dead / Unreachable Extended Skills**: Keeping `listSkillCatalog()` returning only 4 skills by default (`includeExtended = false`) breaks discovery because `tools.ts:377` (`activate_skill.parameters.properties.skill_id.description`), `skills.ts:88` (`buildSkillCatalogPrompt()`), and `mcp/server.ts:324` (`prompts/list`) all call `listSkillCatalog()`. Either the 2 new skills (`blocker-diagnosis-coach`, `memory-constraint-curator`) are completely invisible to the LLM and MCP clients, or `buildSkillCatalogPrompt()` / `activate_skill` bypass `listSkillCatalog()` and drift out of sync.
  2. **Hallucinated Tool Names in `blocker-diagnosis-coach`**: Proposal 03 §2.1 specifies `blocker-diagnosis-coach` uses `list_tasks`, `diagnose_plan`, `record_blocker`. Neither `diagnose_plan` nor `record_blocker` exists in `AGENT_TOOLS` (`tools.ts:449-458`); they only exist on the MCP server as `todo_diagnose_plan` and `todo_record_blocker`. An agent activating this Skill will emit invalid tool calls and receive `未知工具：diagnose_plan（白名单外，别调了）`.
  3. **Vercel Serverless `ENOENT` on `SKILL.md`**: Vercel traces static imports from `backend/src/app.ts`. Runtime `fs.readFileSync(path.join(process.cwd(), 'skills/...'))` can fail in Vercel serverless bundles (unimported `.md` assets omitted by NFT, or `process.cwd()` differing between `D:\todo-app` and `D:\todo-app\backend`).
  4. **Unwired Turn-State Latching**: Neither `runAgent` (`loop.ts`) nor `runChatGraph` (`graph.ts:33-46`) stores `activeSkills` in state or filters `buildToolDefs()` per turn; `activate_skill` is a stateless read tool.
- **Required Revisions**:
  - Separate `listCoreSkillCatalog()` (or `listSkillCatalog()` kept at 4 for the existing contract) vs explicit `listActiveSkillCatalog()` / `listExtendedSkills()`? Better: verify whether `mcp-skills-memory.test.ts` can/cannot be updated; if `listSkillCatalog()` MUST stay length 4 for backward compatibility, explicitly specify which callers (`buildSkillCatalogPrompt`, `activate_skill`, `prompts/list`) pass `{ includeExtended: true }` (or call `listAllSkills()`), so all 6 are reachable while `listSkillCatalog()` remains 4.
  - Either register `diagnose_plan` and `record_blocker` (delegating to `execution-assistant.ts`) in `AGENT_TOOLS` OR restrict `blocker-diagnosis-coach` `recommendedTools` strictly to existing `AGENT_TOOLS` (`list_tasks`, `read_memory`, `write_memory`).
  - Use `import.meta.url` (`fileURLToPath`) with `try` resolution across candidate paths **plus** compiled/embedded TypeScript fallback definitions in `skills.ts` so Vercel/bundled/test environments never `ENOENT`.
  - Define exact `activeSkills` state propagation in both `runAgent` and `ChatState` (`graph.ts`) if tool-gating is claimed, or drop the claim of turn-scoped tool hiding until wired.

---

### C2 [Critical] — `wardrobe-agent` Skill Coverage Gaps & `_context(db, uid)` Test Contract Breakage
- **Evidence**:
  - `wardrobe-agent/backend/app/services/llm_agent.py:26-38,141-178,190-237`
  - `wardrobe-agent/backend/tests/test_production.py:68-72`
- **Concrete Counterexamples**:
  1. **Missing Modes (`multi`, `followup`)**: `llm_agent.py` serves 6 modes (`single`, `pk`, `verify_arrival`, `rescue`, `size_chart`, `multi`) plus `followup`. Proposal 03 §2.2 defines only 5 skills, leaving `resolve_skill_for_mode("multi")` and `followup` unhandled (crash or silent wrong SOP).
  2. **Breaks `test_production.py:68`**: `test_episodic_memory_included_in_llm_context` directly invokes `llm_agent._context(db, uid)` (no `mode` arg) and asserts `"历史决策摘要" in ctx` and `"面料透肉起球" in mem["近期退货教训"]`. Additionally, `context_builder.py` referenced in §2.2 does not exist yet in `wardrobe-agent`.
  3. **Dead `effect_policy` Field**: `llm_agent.py` uses single-shot structured JSON output (`response_format={"type": "json_object"}`) with zero tool-calling loop, making `WardrobeSkill.effect_policy` unconsumed dead metadata.
- **Required Revisions**:
  - Add `multi-item-flatlay` (mode `multi`) and `consult-followup` (mode `followup`, or explicit mode mapping) so every `llm_agent` entry point resolves deterministically.
  - Keep `llm_agent._context(db, uid, required_context=None)` backward-compatible (returning full context when `required_context is None`) so `test_production.py` passes unchanged.
  - Replace the unused `effect_policy` on `WardrobeSkill` with actionable context/output invariants (e.g., `output_schema`, `required_context`, `inject_history: bool`), or explicitly bind it to MCP prompt/tool policy.

---

### C3 [Critical] — `todo-app` MCP Server: `user_memories` Schema Mismatch, Cross-User Trace Leak, & Security/Quota Bypasses
- **Evidence**:
  - `D:\todo-app\backend\schema.sql:66-74` (`user_memories`), `109-158` (`plan_step_events`, `chat_step_events`, `chat_tool_effects`)
  - `D:\todo-app\backend\src\app.ts:99-116` (`/api/mcp`)
  - `D:\todo-app\backend\src\mcp\server.ts:189-272`
  - `D:\todo-app\backend\src\execution-assistant.ts:649-656`
  - `D:\todo-app\backend\src\ai\quota.ts:277`
- **Concrete Counterexamples**:
  1. **SQL Crash on Non-Existent Columns**: Proposal 03 §3.2 defines `todo_upsert_constraint` with `topicKey` & `expiresAt` in `user_memories` and `todo://memories/constraints` filtering `status='active'`. `schema.sql:66-74` has **no `topic_key`, `expires_at`, or `status` columns** on `user_memories`. Running queries against them throws Postgres `42703` (`undefined_column`). Any additive schema extension must also respect R4 (`ALTER TABLE plan_runs` count = 4).
  2. **Cross-User Data Leak in `todo_get_execution_trace`**: `plan_step_events`, `chat_step_events`, and `chat_tool_effects` (`schema.sql:109-158`) have **no `user_id` column** (only `run_id`). Querying by `runId` without `JOIN plan_runs` / `JOIN chat_turns` on `user_id = $2` leaks another user's step traces and tool payloads; non-UUID `runId` also triggers `22P02` 500s if not pre-checked with `UUID_RE`.
  3. **Quota, Cost Ledger & Content-Security Bypass on `/api/mcp`**:
     - `app.ts:99` mounts `/api/mcp` with `requireAuth` **without `contentSecurityMiddleware`**, bypassing WeChat content filtering on `todo_create_task`, `todo_record_blocker`, and `todo_upsert_constraint`.
     - `server.ts:256,266` (`todo_search_kb`, `todo_recall_memory`) and proposed `todo_recall_raw_evidence` call `resolveUserKey()` instead of `authorizeAiCall()` + `recordAiUsage()`, allowing unlimited un-metered DashScope `embed`/`rerank` calls on the platform shared key.
     - MCP write tools have no `WriteBudget` / per-request rate or batch cap, nor `IdempotencyRecord` protection.
  4. **Incomplete Read-Only Guard**: Proposal 03 §3.2 blocks 4 write tools under `readOnly=true`, but **misses `todo_weekly_review({ saveMemory: true })`**, which writes to `user_memories` (`execution-assistant.ts:649-656`), and ignores `todo_today_focus` / `todo_weekly_review` writing to `ai_usage_ledger`.
- **Required Revisions**:
  - Align `todo_upsert_constraint` & `todo://memories/constraints` explicitly with `schema.sql` (either define exact additive columns in `user_memories` coordinated with Proposal 02 without touching `ALTER TABLE plan_runs`, or encode structured prefix/metadata within existing `user_memories` schema + `MemoryRepo` tests).
  - Mandate `JOIN chat_turns` / `JOIN plan_runs` with `user_id = $2` + `UUID_RE.test(runId)` + `isArray` param rejection in `todo_get_execution_trace`.
  - Mount `contentSecurityMiddleware` (or `assertContentAllowed`) on MCP write paths, route `todo_search_kb` / `todo_recall_memory` / `todo_recall_raw_evidence` / `todo_today_focus` / `todo_weekly_review` through `authorizeAiCall` + `recordAiUsage` (or offline-only deterministic mode when configured), and block or force `saveMemory=false` on `todo_weekly_review` when `readOnly=true`.

---

### C4 [Critical] — `wardrobe-agent` MCP: Cross-User Cost Leak (`wardrobe_budget_status`), Type-Confusion 500s, & Undefined Write Idempotency
- **Evidence**:
  - `wardrobe-agent/backend/app/mcp_server.py:99-108,115,134-148,166`
  - `wardrobe-agent/backend/app/deps.py:38-42`
  - `wardrobe-agent/backend/app/models.py:136-145` (`IdempotencyRecord`)
- **Concrete Counterexamples**:
  1. **Cross-User Spend Leak**: `wardrobe_budget_status` (`mcp_server.py:101`) queries `select(ModelCall).where(ModelCall.started_at >= month)` **without `ModelCall.user_id == uid`**, exposing total platform/other-users' model usage to any caller.
  2. **JSON-RPC Type-Confusion 500s**: `mcp_server.py:115,135` uses `params = payload.get("params") or {}` and `args = params.get("arguments") or {}`. If a client sends `"params": []` or `"arguments": "bad"`, `params.get(...)` or `args.get(...)` raises `AttributeError` → HTTP 500. (Same in `todo-app/backend/src/mcp/server.ts:159`, where `typeof req.params === 'object'` passes for arrays `[]`.)
  3. **Unspecified Write Idempotency & Auth Boundary**: Proposal 03 §3.3 states mutating MCP tools require `allow_write=True` and "idempotency validation", but defines zero write tool schemas or `idempotency_key` parameters (while `IdempotencyRecord` in `models.py` is tied to HTTP `request_hash`). Additionally, when `demo_mode=True` (`deps.py:38-42`), `X-User-Id` trusts arbitrary integers without auth, so production/beta deployments must assert `not settings.demo_mode` on external MCP exposure.
- **Required Revisions**:
  - Scope `wardrobe_budget_status` to return **user-scoped** call counts/spend (`ModelCall.user_id == uid`) plus only boolean/threshold-level `budget_warn_80pct` (never raw other-user spend if multi-tenant privacy is required, or clearly separate `user_spent_yuan` vs `platform_budget_warn`).
  - Explicitly validate `isinstance(params, dict)` and `isinstance(args, dict)` (and `!Array.isArray(req.params)` in `server.ts`), returning JSON-RPC `-32602` on non-object params/arguments.
  - Keep `wardrobe-agent` MCP strictly read-only (`read_only=True` enforced, no write tools exposed until `idempotency_key` + `IdempotencyRecord` contract is concretely defined).

---

### C5 [High] — Severe SSRF Bypass in `mcp-bridge.ts` (`isAllowedMcpUrl` & `fetch` Redirects / DNS Rebinding)
- **Evidence**:
  - `D:\todo-app\backend\src\agent\mcp-bridge.ts:17-34,55-77`
  - Proposal 03 §3.1 item 2
- **Concrete Counterexamples**:
  1. `isAllowedMcpUrl` permits **any `https://` URL** except 3 literal strings (`169.254.169.254`, `metadata.google.internal`, `0.0.0.0`):
     - `https://10.0.0.1/mcp`, `https://172.16.0.1/mcp`, `https://192.168.1.1/mcp` (RFC1918 private networks) → **Allowed**.
     - `https://[::1]/mcp`, `https://[::ffff:169.254.169.254]/mcp`, `https://[fe80::1]/mcp`, `https://[fc00::1]/mcp` (IPv6 loopback/mapped/link-local/ULA) → **Allowed**.
     - `https://100.100.100.200/latest/meta-data/` (Alibaba Cloud ECS metadata, directly relevant to DashScope/Aliyun deployments), `https://2852039166/mcp` (integer IP), `https://169.254.169.254./mcp` (trailing dot) → **Allowed**.
  2. `rpcCall()` (`mcp-bridge.ts:60`) calls `fetch()` with default `redirect: 'follow'`: an allowed `https://evil.example/mcp` can return `302 Location: http://169.254.169.254/...` or `http://127.0.0.1:3000/...` and pivot into internal services. No pre-connect `dns.lookup` check prevents DNS rebinding.
- **Required Revisions**:
  - Normalize hostnames (strip trailing `.` and IPv6 brackets), reject non-canonical/integer/octal IP literals, block all private/loopback/link-local/CGNAT/ULA CIDR ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `100.64.0.0/10`, `127.0.0.0/8`, `0.0.0.0/8`, `::1`, `fe80::/10`, `fc00::/7`, `::ffff:0:0/96` mapped IPv4) on **both** `http:` and `https:` (except explicit `http://127.0.0.1` / `localhost` allowlist).
  - Resolve DNS (`dns.lookup(..., { all: true })`) before connecting and reject if any resolved address falls in blocked CIDRs (unless explicitly configured local dev `127.0.0.1`/`localhost`).
  - Pass `redirect: 'error'` (or `'manual'` and reject `3xx`) to `fetch()` in `rpcCall()`.

---

### C6 [High] — Resilient MCP Bridge Flaws vs `SunntoCoach/resilient_mcp.py`: Stale Config Keying, Cooldown Disconnect on `tools/call`, and Unconsumed `_DEGRADED`
- **Evidence**:
  - `D:\todo-app\backend\src\agent\mcp-bridge.ts:36-53,79-132`
  - `SunntoCoach/agent_service/integrations/resilient_mcp.py:51-114`
  - `SunntoCoach/agent_service/coach/agent.py:172-203,301-310`
  - Proposal 03 §3.1
- **Concrete Counterexamples**:
  1. **Stale Cache & Unbounded Map on `MCP_EXTERNAL_SERVERS` Change**: Unlike SuuntoCoach's static singleton clients, `mcp-bridge.ts` parses `process.env.MCP_EXTERNAL_SERVERS` per call. Keying `_lastGoodTools` and `_health` solely by `server.name` means rotating a server's `url` under the same `name` returns **stale tool schemas from the previous URL** (or inherits old cooldown), and removed servers leak entries in module-level Maps indefinitely.
  2. **`tools/call` Ignores Cooldown & Doesn't Surface Failures**: When `listExternalMcpTools()` is in 30s cooldown and returns cached `_lastGoodTools`, the model calls `callExternalMcpTool()`, which has **no cooldown short-circuit** (still burning `5,000ms` timeout per tool call) and **no `markDegraded` update** if a server dies *after* `tools/list` succeeded.
  3. **Unconsumed `_DEGRADED` Registry**: In `SunntoCoach`, `CoachAgent._prepare_model_input()` injects `build_degraded_notice(degraded_mcp_names())` so the LLM tells the user the service is temporarily down instead of pretending it doesn't exist or fabricating data. Proposal 03 adds `getMcpDegradedStatus()` **without wiring it into `buildChatContext()`, `runAgent()`, or `runChatGraph()`**, leaving it an unconsumed interface.
  4. **Missing Credential Hook**: §3.1 cites SuuntoCoach's `McpCredentialProvider.get_credential(server_name, user_id)`, yet defines no per-user credential resolver hook in `ExternalMcpServerConfig` or `callExternalMcpTool(server, tool, args, ctx?)`.
- **Required Revisions**:
  - Key cache/health state by `${server.name}\0${server.url}` (and prune entries absent from current `loadExternalMcpServers()`, or cap map size).
  - Have `callExternalMcpTool()` check the server's cooldown circuit breaker (failing fast with `{ ok: false, degraded: true, error: ... }`) and update `consecutiveFailures` / `markDegraded()` on transport/5xx errors.
  - Wire `getMcpDegradedStatus()` into `runAgent` / `runChatGraph` (transient per-turn system notice, mirroring `coach/agent.py:183-203`, never persisted to `chat_messages`), and explicitly define optional `resolveExternalMcpCredential(serverName, userId)` hook if per-user auth is claimed.

---

### C7 [High] — Bypassable `readOnly` Prefix Filter & Cold-Start Schema Validation Paradox in `mcp-bridge.ts`
- **Evidence**:
  - `D:\todo-app\backend\src\agent\mcp-bridge.ts:109-132`
  - Proposal 03 §3.1 item 2
- **Concrete Counterexamples**:
  1. **Trivial Denylist Bypass**: Blocking only `delete_`, `drop_`, `write_`, `update_`, `create_` fails against `todo_create_task`, `todo_complete_task`, `todo_record_blocker`, `remove_item`, `patch_record`, `set_status`, `upsert_note`, `post_webhook`, `execute_sql`, or uppercase `DELETE_task`. It also ignores MCP's standard `annotations.readOnlyHint`.
  2. **Boolean Ambiguity**: Proposal 03 mixes `readOnly` (default `true`) and `allowWrite: true` on `ExternalMcpServerConfig` without defining precedence.
  3. **Cold-Start Schema Validation Paradox**: Validating `args` against *cached* `inputSchema` breaks in Vercel serverless if a warm/new instance handles `callExternalMcpTool` directly without first calling `listExternalMcpTools` (e.g., if the model already saw tool names in conversation history): `_lastGoodTools` is empty, so validation either wrongly rejects valid calls or silently skips validation.
- **Required Revisions**:
  - Replace dual flags with a single explicit `allowWrite?: boolean` (default `false`) or `readOnly?: boolean` (default `true`), plus an explicit `allowedTools?: string[]` allowlist (or require `annotations?.readOnlyHint === true` / expanded verb matching including `*_create*`, `*_delete*`, `remove_`, `set_`, `patch_`, `upsert_`, `execute_`, `post_`, `send_` case-insensitively).
  - On cold cache during `callExternalMcpTool`, perform a single-server `tools/list` warm-up fetch (respecting cooldown) to obtain `inputSchema` before validating `args`, rather than failing or skipping validation.

---

### C8 [High] — Prompt Injection, Missing Fencing & Unbounded Payload Size in Raw Evidence / History / External MCP
- **Evidence**:
  - `D:\todo-app\backend\src\mcp\server.ts:140-145,250-272`
  - `D:\todo-app\backend\src\agent\mcp-bridge.ts:120-124`
  - `D:\todo-app\backend\src\agent\persona.ts:41`
  - `wardrobe-agent/backend/app/mcp_server.py:136-142`
  - Proposal 03 §3.1–3.3
- **Concrete Counterexamples**:
  1. **Unfenced Untrusted Content**: `todo_recall_raw_evidence`, `todo_search_kb`, `wardrobe_search_history`, and `wardrobe_get_session_trace` return user-authored or imported text (`kb_items`, `chat_messages`, `ConsultMessage`, `SavingRecord.reason`) verbatim with **no `DATA_FENCE` / untrusted-data framing or per-item length truncation**, enabling indirect prompt injection when consumed by an agent.
  2. **Unbounded Response Payloads**: `textResult` in `todo-app/backend/src/mcp/server.ts:142` and `mcp_server.py:141` serialize entire result sets with no byte/item cap (`todo_list_tasks` or `todo://tasks/open` with hundreds of tasks × 2000-char descriptions, or raw `chat_messages`), risking context-window blowup or serverless payload limits.
  3. **Broken JSON Truncation & Weak Fence in `mcp-bridge.ts:123`**: `DATA_FENCE + serialized.slice(0, 4000)` produces **malformed JSON** whenever output >4000 chars and relies on a plain-text prefix (`DATA_FENCE`) that remote content can spoof via `\n\n【系统提示】` or newline breakouts; `listExternalMcpTools()` also exposes raw remote `description` strings unfiltered.
- **Required Revisions**:
  - Wrap all retrieved raw evidence, KB snippets, and historical messages in explicit untrusted-data envelopes (e.g., `{ untrustedDataNotice: DATA_FENCE, items: [...] }` with per-snippet truncation `<= 300-500` chars and control-tag stripping).
  - Enforce bounded `limit` & total serialized character caps on both MCP servers (`server.ts` and `mcp_server.py`), and in `mcp-bridge.ts` wrap truncated remote text inside a valid JSON object (`JSON.stringify({ untrusted: true, truncated, data: serialized.slice(0, 3500) })`) after `DATA_FENCE`, plus sanitize/truncate remote tool `description` (<= 200 chars, strip newlines/system tags).

---

### C9 [Medium] — `matchSkillByIntent` Collision/Threshold Drift & `local` vs UUID Identity Mismatch
- **Evidence**:
  - `D:\todo-app\backend\src\agent\skills.ts:94-98`
  - `D:\todo-app\backend\tests\mcp-skills-memory.test.ts:42-43`
  - `D:\todo-app\backend\scripts\mcp-server.ts:17`
  - `D:\todo-app\backend\src\execution-assistant.ts:113-116`
- **Concrete Counterexamples**:
  1. Proposal 03 §2.1 proposes changing `matchSkillByIntent` to *"scores above threshold"* without specifying the scoring formula or threshold. Fuzzy/BM25 scoring can trigger false-positive SOP injection on casual chat (re-introducing Skill Tax) or misroute `mcp-skills-memory.test.ts:42-43` exact cases (`'帮我做一下本周的周复盘'`, `'我今天做什么最合适'`).
  2. `scripts/mcp-server.ts:17` assigns `userId = 'local'` for `JsonRepo`, whereas `MemoryRepo`, `PlanRepo`, and `ChatTurnRepo` pass `userId` to `$1::uuid` Postgres queries. If `todo_get_execution_trace` / `todo_recall_raw_evidence` / `todo_upsert_constraint` don't check `env.REPO_MODE === 'json'` and normalize `'local'` via `normalizePgUserId` (as `execution-assistant.ts:113-116` does), local/hybrid runs crash with Postgres `22P02` or unguarded pool errors.
- **Required Revisions**:
  - Specify deterministic scoring rules for `matchSkillByIntent` (exact trigger hits + bounded normalized token overlap with explicit tie-breaker & minimum threshold) and require unit tests covering both the existing exact cases and negative (no-match) cases.
  - Guard all Postgres-backed MCP tools/resources in `server.ts` with `if (!getDatabaseUrl() || env.REPO_MODE === 'json')` graceful local responses and `normalizePgUserId(ctx.userId)`.


---

## Round 2: Architect Rebuttal & Revised Design

All 9 Critic findings (`C1`–`C9`) are accepted and resolved in `proposals/03_skills_mcp_proposal.md` (Round 2):

1. **C1 (`listSkillCatalog` split, hallucinated tool names, Vercel `SKILL.md` bundling, turn latching)**: **Accepted**. Preserved `listSkillCatalog()` at 4 core skills by default (`mcp-skills-memory.test.ts` intact) while wiring `buildSkillCatalogPrompt({ includeExtended: true })`, `activate_skill`, and MCP `prompts/list` to `listAllSkills()` (all 6 skills). Registered `diagnose_plan` and `record_blocker` in `AGENT_TOOLS` delegating to `execution-assistant.ts` so `blocker-diagnosis-coach` matches `AGENT_TOOLS` 1-to-1. Added `import.meta.url` resolution + embedded TS fallback in `skills.ts` for Vercel serverless, and wired `activeSkills` into `runAgent` & `ChatState`.
2. **C2 (`wardrobe-agent` missing `multi`/`followup` skills, `_context` compat, dead `effect_policy`)**: **Accepted**. Added `multi-item-flatlay` (`multi`) and `consult-followup` (`followup`) for full 7-mode coverage; kept `llm_agent._context(db, uid, required_context=None)` backward-compatible for `test_production.py`; replaced dead `effect_policy` with actionable `required_context`, `output_schema`, and `inject_history`.
3. **C3 (`todo-app` MCP schema alignment, trace leak, quota/security bypasses, `readOnly` gap)**: **Accepted**. Aligned `todo_upsert_constraint` & `todo://memories/constraints` with Proposal 02's `user_memories` governance; mandated `UUID_RE` pre-check + `INNER JOIN plan_runs`/`chat_turns ON user_id = $2` in `todo_get_execution_trace`; added `assertContentAllowed` on MCP writes; routed MCP AI/RAG calls through `authorizeAiCall` + `recordAiUsage`; blocked `todo_weekly_review({ saveMemory: true })` under `readOnly=true`.
4. **C4 (`wardrobe-agent` MCP cross-user `ModelCall` leak, JSON-RPC type-confusion, write idempotency)**: **Accepted**. Scoped `wardrobe_budget_status` to `ModelCall.user_id == uid` (user spend + boolean `platform_budget_warn_80pct` only); enforced `isinstance(params, dict)` / `isinstance(args, dict)` (`!Array.isArray(...)` in TS) returning `-32602`; kept `wardrobe-agent` MCP strictly read-only.
5. **C5 (SSRF bypasses in `mcp-bridge.ts`)**: **Accepted**. Hardened `isAllowedMcpUrl` with hostname normalization, non-canonical IP rejection, full private/loopback/link-local/CGNAT/ULA/Alibaba-metadata (`100.100.100.200`, `::1`, `::ffff:0:0/96`, etc.) CIDR blocking on both `http:` and `https:`, pre-connect `dns.lookup(..., { all: true })` verification, and `redirect: 'error'` on `fetch()`.
6. **C6 (Bridge cache key, `tools/call` cooldown, unconsumed `_DEGRADED`, credential hook)**: **Accepted**. Keyed bridge caches by `${server.name}\0${server.url}` with pruning; enforced cooldown + `markDegraded` on both `listExternalMcpTools()` and `callExternalMcpTool()`; wired `getMcpDegradedStatus()` as a transient turn notice in `runAgent` / `runChatGraph`; defined optional `ExternalMcpCredentialResolver` hook.
7. **C7 (`readOnly` prefix bypass & cold-start schema paradox)**: **Accepted**. Unified onto `allowWrite?: boolean` (default `false`) + `allowedTools?: string[]` + `annotations?.readOnlyHint` + expanded verb matching; added single-server `tools/list` warm-up on cold cache in `callExternalMcpTool`.
8. **C8 (Prompt injection, broken JSON truncation, unbounded payloads)**: **Accepted**. Wrapped raw evidence/history/remote MCP responses in valid JSON `{ untrusted: true, truncated, data }` / `{ untrustedDataNotice: DATA_FENCE, items }` envelopes with per-snippet caps (`<= 350` chars), total response caps, and sanitized remote tool descriptions (`<= 200` chars).
9. **C9 (`matchSkillByIntent` determinism & `'local'` vs UUID guard)**: **Accepted**. Specified exact-trigger (`1.0`) + normalized Han-bigram overlap (`>= 0.45`) rules with negative test cases, and guarded all Postgres-backed MCP tools with `REPO_MODE === 'json'` / `getDatabaseUrl()` checks + `normalizePgUserId(ctx.userId)`.

---

## [Round 2: Critic Re-Audit & Verdict]

### Re-Audit Verification (C1–C9)

- **C1 (`todo-app` Skill Registry, Tool Alignment, Vercel Bundling, Turn Latching)**: **RESOLVED**. Keeping `listSkillCatalog()` at 4 preserves `mcp-skills-memory.test.ts:41` while routing `buildSkillCatalogPrompt({ includeExtended: true })`, `activate_skill`, and `prompts/list` through `listAllSkills()` eliminates silent divergence. Adding `diagnose_plan` and `record_blocker` to `AGENT_TOOLS` aligns `blocker-diagnosis-coach` 1-to-1; `import.meta.url` + embedded TS fallback prevents Vercel `ENOENT`; `activeSkills` is wired into both `runAgent` and `ChatState`.
- **C2 (`wardrobe-agent` 7-Mode Skills & `_context` Compatibility)**: **RESOLVED**. All 7 `llm_agent.py` modes (`single`, `pk`, `verify_arrival`, `rescue`, `size_chart`, `multi`, `followup`) are covered; dead `effect_policy` is replaced with `required_context`, `output_schema`, `inject_history`; `llm_agent._context(db, uid, *, required_context=None, ...)` preserves `test_production.py:68`.
- **C3 (`todo-app` MCP Schema, Trace Isolation, Quota/Security, Read-Only)**: **RESOLVED**. `todo_upsert_constraint` & `todo://memories/constraints` align with Proposal 02's `user_memories` additive columns (preserving `ALTER TABLE plan_runs` == 4); `todo_get_execution_trace` enforces `UUID_RE` + `INNER JOIN plan_runs`/`chat_turns ON user_id`; MCP writes call `assertContentAllowed`; AI/RAG MCP tools route through `authorizeAiCall`/`recordAiUsage`; `readOnly` blocks `todo_weekly_review({ saveMemory: true })`.
- **C4 (`wardrobe-agent` MCP Privacy, Type Validation, Read-Only)**: **RESOLVED**. `wardrobe_budget_status` filters `ModelCall.user_id == uid` (exposing only boolean `platform_budget_warn_80pct`); JSON-RPC `params` and `arguments` enforce plain-dict / non-array-object checks (`-32602`); `wardrobe-agent` MCP remains strictly `read_only=True`.
- **C5 (`mcp-bridge.ts` SSRF Hardening)**: **RESOLVED**. Blocks private/loopback/link-local/CGNAT/ULA/Alibaba-metadata (`100.100.100.200`, `::1`, `::ffff:0:0/96`, etc.) CIDRs on both `http:` and `https:` (retaining `http://127.0.0.1` & `localhost` local dev test exception), rejects non-canonical IP literals, performs pre-connect `dns.lookup(..., { all: true })` inside `rpcCall()`, and sets `redirect: 'error'`.
- **C6 (Resilient MCP Bridge State, Cooldown & `_DEGRADED`)**: **RESOLVED**. Caches/health keyed by `${server.name}\0${server.url}` with pruning; cooldown & `markDegraded()` shared across `listExternalMcpTools()` and `callExternalMcpTool()`; `getMcpDegradedStatus()` surfaced as a transient non-persisted turn notice in `runAgent` / `runChatGraph`; `ExternalMcpCredentialResolver` hook defined.
- **C7 (Read-Only Policy & Cold-Start Schema Validation)**: **RESOLVED**. Single unambiguous `allowWrite?: boolean` (default `false`) + `allowedTools` + `annotations?.readOnlyHint === false` + expanded case-insensitive mutating verb pattern; cold-start single-server `tools/list` warm-up before `args` validation.
- **C8 (Prompt Injection, Valid JSON Envelope & Bounded Payloads)**: **RESOLVED**. Raw evidence, history, and external MCP outputs use valid JSON untrusted-data envelopes (`{ untrusted: true, truncated, data }` / `{ untrustedDataNotice, items }`) with per-snippet (`<= 350` chars), tool description (`<= 200` chars), list limit (`<= 20`/`<= 30`), and total payload (`<= 16_000` chars) caps.
- **C9 (`matchSkillByIntent` & `'local'` vs UUID Guard)**: **RESOLVED**. Deterministic exact-trigger (`1.0`) + Han-bigram (`>= 0.45`) scoring specified; Postgres-backed MCP tools guard `getDatabaseUrl()` / `REPO_MODE === 'json'` and apply `normalizePgUserId(ctx.userId)`.

### Verdict: `CONVERGED`

All Critical, High, and Medium objections (`C1`–`C9`) are resolved with no remaining `OPEN_OBJECTION`s.

### Binding Implementation Invariants
1. **No Regression on Existing Tests/Contracts**: `listSkillCatalog()` MUST return 4 core skills by default (`mcp-skills-memory.test.ts:41`), `isAllowedMcpUrl` MUST continue allowing `http://127.0.0.1` / `http://localhost` (`mcp-skills-memory.test.ts:154`), `callExternalMcpTool` output MUST retain `DATA_FENCE` (`只作背景引用`) inside valid JSON, and `wardrobe_agent` `llm_agent._context(db, uid)` MUST stay zero-optional-arg backward-compatible (`test_production.py:68`).
2. **Safe Error & Local-Mode Handling in New `AGENT_TOOLS`**: `diagnose_plan` and `record_blocker` in `tools.ts` MUST catch `execution-assistant.ts` errors into `{ ok: false, error }`, guard `diagnose_plan` when `!getDatabaseUrl() || env.REPO_MODE === 'json'`, and respect `ctx.writeBudget` if `record_blocker` writes episodic memory.
3. **Sync Load vs Async DNS Check**: `loadExternalMcpServers()` MUST remain synchronous (preserving existing callers/tests), while `dns.lookup(..., { all: true })` SSRF verification executes asynchronously in `rpcCall()` prior to `fetch(..., { redirect: 'error' })`, and `resetMcpBridgeStateForTests()` clears both `_lastGoodTools` and `_health`.
4. **Auth & Isolation Boundaries**: `todo_get_execution_trace` MUST join `plan_runs`/`chat_turns` on `user_id` after `UUID_RE` check; `wardrobe_budget_status` MUST filter `ModelCall.user_id == uid`; `/api/mcp` in `wardrobe-agent` MUST only expose `read_only=True` tools and rely on Bearer auth when `app_env="beta"` (`demo_mode=False`).
