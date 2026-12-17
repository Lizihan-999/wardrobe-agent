# Debate Record 04: Production Rollout Plan, 5-Group Ablation Framework (A/B/C/D/E), Business Flow Simulation & Release Packaging

## [Round 1: Proposal Summary]

Proposal 04 defines the verification, rollout, and release-packaging architecture across both target repositories (`D:\todo-app\` and `wardrobe-agent`) while keeping `SunntoCoach` read-only:
1. **5-Group Offline/Live Ablation Framework (A/B/C/D/E)**: Compares `base + current_input` (A), `base + full_fitting_history` (B), `base + raw_history_rag` (C), `base + structured_long_term_memory` (D), and `base + structured_memory + on_demand_raw_rag` (E) via `D:\todo-app\backend\scripts\eval-ablation.ts` (`>=30` scenarios in PGlite) and `wardrobe-agent/backend/app/eval_ablation.py` (`>=30` scenarios in isolated SQLite), reporting task success, personalization accuracy, constraint violation rate, stale memory misuse rate, avg tokens/turn, P95 latency, and 95% CIs.
2. **End-to-End Business Flow Simulation**:
   - `D:\todo-app\` (`backend/tests/business-flow-sim.test.ts` & `backend/scripts/sim-business-flow.ts`): 6-turn lifecycle covering chitchat gating, hard constraint capture, conflict supersede, KB upload + query-first RAG/rerank, goal planning + partial edit + blocker feedback, replanning + skill activation + MCP JSON-RPC trace checks.
   - `wardrobe-agent` (`backend/tests/test_business_flow_sim.py`): onboarding/profile/size chart, 15-item wardrobe seeding, `analyze -> buy -> verify-arrival -> return_arrival -> undo-return -> re-consult`, adaptive multimodal followup gating, and MCP end-to-end verification.
3. **Production Rollout & Release Packaging**: Feature flags (`AI_RAG_ROUTER`, `AI_RAG_MODE`, `AI_ADAPTIVE_CONTEXT`, `AI_TRAJECTORY_FEEDBACK`, `MCP_READ_ONLY`, `APP_ENV`, `ADAPTIVE_CONTEXT_ENABLED`, `RAG_LIVE_ENABLED`), enhanced `deploy/package_release.py` with `verify_package()` + `test_deploy.py`, and pre-merge safety gates (`useTasks.ts` SHA256 unchanged, `ALTER TABLE plan_runs` == 4, 17 tables / 14 indexes, zero `.env` reads, zero Neon prod writes, zero paid API cost by default).

---

## [Round 1: Critic Refutations]

### C1 [BLOCKER] — Tautological Offline Ablation Scorer & Uncalibrated Group B / C / E Confounds
- **Evidence**:
  - Proposal 04 §1.3 states `eval-ablation.ts` and `eval_ablation.py` use a `"deterministic rule/scoring simulator"` with zero external LLM calls, and §1.1 defines Group B as `"maximum raw conversation/session/wardrobe history that fits in context window"` while Group C is `"unconditional vector/lexical RAG over raw past messages/sessions"`.
  - In existing `wardrobe-agent/backend/app/eval_suite.py:141-196`, `_offline_case_payload()` simply constructs the expected JSON from `case["expected"]` rather than executing a context-dependent decision policy.
- **Concrete Failure Counterexamples**:
  1. **Circular Context-Inspection Bias**: If the offline simulator scores arm $X$ by checking whether the gold constraint appears in $X$'s context string and stale rules do not, Group E wins tautologically by construction without proving downstream behavioral improvement. Conversely, if Group B's simulator hardcodes "any stale rule in raw history triggers `stale_memory_misuse=1`", it artificially penalizes Group B even when a newer turn supersedes the older turn later in the chronological window.
  2. **Uncalibrated Group B Window & Modal Budget**: Proposal 04 never defines a shared `MAX_CONTEXT_TOKENS` (e.g., `4000` text tokens + explicit VL image token budget from `metering.py`) or deterministic truncation/lost-in-the-middle mechanics for Group B. Comparing Group B dumping 80 `WardrobeItem` rows + 50 sessions + 4 images (~32k VL tokens) against Group E on an uncalibrated token counter makes `avg_tokens(E) < avg_tokens(B)` trivial and non-informative.
  3. **Retriever Confound (C vs E)**: If Group C calls legacy `keywordPatterns()` (broken whole-sentence `%q%` `ILIKE` in `hybrid.ts:106-113`) while Group E uses Proposal 01's upgraded `rag-router` + BM25/TF-IDF + RRF + `localRerank`, the C-vs-E delta confounds **retriever upgrade** with **adaptive memory governance**.
  4. **Incomplete Exit-Code Gate Allowing Degenerate Solutions**: Proposal 04 §1.3 only exits non-zero if `constraint_violation_rate(E) > min(A,C,D)`, `stale_memory_misuse_rate(E) > min(C,D)`, or `avg_tokens(E) >= avg_tokens(B)`. A trivial policy that drops context and refuses/outputs empty plans achieves `constraint_violation_rate = 0`, `stale_memory_misuse_rate = 0`, and minimal tokens while collapsing `task_success_rate` and `personalization_accuracy`.
- **Required Revisions**:
  1. **Blind Context-Conditioned Simulator**: The offline evaluator for both repos MUST separate **Context Assembly (Arm A/B/C/D/E)** from a **Blind Decision/Response Policy** that receives *only* `(assembled_prompt_or_messages, current_query)` (no DB access, no gold flags) and applies deterministic conflict-resolution/evidence-extraction/constraint-adherence rules strictly over what is visible in the assembled context (modeling positional attention / recency bias / truncation loss in B, conflicting-chunk ambiguity in C, missing raw-detail failure in A/D, and clean P1/P2/P3/P4 signal in E).
  2. **Exact Shared Budget & Equal-Retriever Invariant**: Fix a shared `MAX_CONTEXT_TOKENS` (e.g., `4000` text tokens; `wardrobe-agent` VL budget explicitly separated into `text_tokens` + `image_tokens`), and enforce that **Group C and Group E use the exact same Proposal 01 retriever (`hybridSearch` / `WardrobeRagPipeline`)**—the sole independent variables being `P1/P2/P3` governance and query-first `P4` gating.
  3. **Complete Acceptance Gate**: Extend the non-zero exit gate in both `eval-ablation.ts` and `eval_ablation.py` to also enforce:
     - `task_success_rate(E) >= max(A, C, D)` (and strictly `> task_success_rate(D)` on the `raw_evidence_recall` slice);
     - `personalization_accuracy(E) >= max(A, C)`;
     - `avg_tokens(E) < avg_tokens(B)` (with >=30% reduction on non-RAG / large-wardrobe turns) and `p95_latency_ms` reported cleanly (both local stage `p95_ms` and zero-RAG speedup on chitchat/CRUD).

---

### C2 [BLOCKER] — Insufficient Dataset Scale (`>=30`) & Missing Adversarial Stratification
- **Evidence**:
  - Proposal 04 §1.3 specifies `>=30` scenarios per repo, and reports `95% Bootstrap / Wilson CIs` and `p95_latency_ms`.
- **Concrete Failure Counterexamples**:
  1. **Wide Confidence Intervals & Noisy P95**: At $N=30$, a 95% Wilson CI around `0.80` spans `[0.63, 0.90]` (±13–18%), making deltas between D and E statistically indistinguishable; `p95_latency_ms` on 30 local in-memory cases is determined by the single slowest JIT/GC spike.
  2. **Missing E-vs-D Differentiator & Edge-Case Slices**: Proposal 04 §1.1 claims Group D *"misses detailed long-tail raw evidence / KB docs"*, yet §1.3 does not mandate a dedicated slice where structured memory `P1/P2/P3` is insufficient and only `P4` raw evidence succeeds. Without stratified minimums, a 30-case suite can pass with mostly simple constraint cases where D ties E.
- **Required Revisions**:
  1. Expand each ablation suite (`ablation-scenarios.json` and `ablation-wardrobe-cases.json`) to **>= 60 stratified scenarios** (plus warmup discard for deterministic stage latency measurement), reporting `by_category` breakdowns for all 6 required adversarial slices:
     - **S1 (`preference_override`)**: Explicit updates & polarity flips with high lexical overlap (e.g., `"周三不能排"` → `"改成周三可以、周五不能"`).
     - **S2 (`expired_or_undone`)**: Expired TTL constraints (`expires_at <= now`), `return_undone` sessions, `voided_at != null` savings, and soft-deleted `PitfallRule` (`deleted_at != null`).
     - **S3 (`raw_evidence_needle`)**: Long-tail exact details ("what did I say on day 1?", exact spec/metric buried past char 600 of a KB doc or historical consult thread) — mandatory check that **E strictly outperforms A and D**.
     - **S4 (`chitchat_or_crud_zero_rag`)**: Greetings and pure CRUD commands — mandatory check that **E triggers 0 RAG/embed/rerank calls** and saves tokens/latency vs B/C.
     - **S5 (`unanswerable_noise_rejection`)**: Queries with zero relevant docs/memories — testing that C injects off-topic noise while E's relevance gate returns 0 irrelevant hits.
     - **S6 (`wardrobe_sql_multimodal_gating` / `goal_trajectory_feedback`)**: Large-wardrobe (50+ items) SQL category filtering + text-only vs visual followup image gating in `wardrobe-agent`; blocker (`too_big`) + draft-cut edit trajectory feedback in `todo-app`.

---

### C3 [BLOCKER] — `wardrobe-agent` Business Flow Simulation (`test_business_flow_sim.py`) Bypasses `context_builder` & `llm_agent` Due to `settings.use_mock` & Import-Time Binding
- **Evidence**:
  - `wardrobe-agent/backend/app/services/consult_service.py:25`:
    `def _agent(): return mock_agent if settings.use_mock else llm_agent`
  - `wardrobe-agent/backend/app/routers/wardrobe.py:20`:
    `_agent_module = mock_agent if settings.use_mock else llm_agent` (**evaluated once at module import time!**)
  - `wardrobe-agent/backend/app/config.py:68-77`:
    `use_mock` is `True` whenever `app_env == "demo"`, and `mock_llm=False` in `demo` raises `RuntimeError`. Conversely, `app_env == "beta"` requires `wx_app_id`, `wx_app_secret`, `invite_code`, `llm_api_key`, `llm_base_url` (`https://`), `llm_model`, and `account.py:30-43` makes live HTTPS calls to `api.weixin.qq.com/sns/jscode2session`, while `llm_agent.py:90-104` creates an `OpenAI(...)` HTTPS client.
  - `wardrobe-agent/backend/app/services/decision_service.py:48-49`:
    `_immediate()` calls `engine.connect()` directly from `app.database`, bypassing FastAPI `get_db` overrides.
- **Concrete Failure Counterexamples**:
  1. If `test_business_flow_sim.py` uses `FastAPI TestClient(app)` under default `APP_ENV=demo`, `POST /api/consult/analyze` and `POST /api/consult/{id}/followup` route to `mock_agent`, **completely bypassing** the new `context_builder.py`, `WardrobeRagPipeline`, `skill_registry.py`, and adaptive followup image gating!
  2. If the test monkeypatches `settings.app_env = "beta"` after importing `app.main`, `wardrobe.py._agent_module` remains permanently bound to `mock_agent`, and `decision_service._immediate()` writes to the default SQLite `wardrobe.db` instead of `tmp_path` unless `database.engine` and `database.SessionLocal` are both rebound (or `BETA_DATA_DIR` / `APP_ENV=beta` is configured cleanly before app initialization).
  3. In §2.2 Step 3, `decision('buy')` creates `WardrobeItem(status='pending_verify', version=1)`, `return_arrival` increments `version` to `2`, and `POST /api/wardrobe/{id}/undo-return` requires `expected_item_version=2` and only deactivates `PitfallRule` where `source='return' AND source_session_id=session_id` (`decision_service.py:318`). Any stale signal lingering in `ConsultSession.verdict_card_json` or `SavingRecord` must be tested via a **real HTTP re-consult (`POST /api/consult/analyze`)** routed through `context_builder.py`, not `mock_agent`.
- **Required Revisions**:
  1. Fix `wardrobe-agent/backend/app/routers/wardrobe.py` to resolve `_agent()` dynamically (matching `consult_service.py:25`) instead of binding `_agent_module` at import time.
  2. In `test_business_flow_sim.py`, run `TestClient(app)` in **isolated `APP_ENV=beta`** pointing `BETA_DATA_DIR` to `tmp_path`, stubbing **only** the external transport boundaries (`account.exchange_code` for WeChat login + `httpx.Client.send` / `OpenAI` transport for deterministic JSON replies), so the simulation exercises **100% of real FastAPI routes, Bearer auth + `user_locks`, `decision_service._immediate()`, `consult_service`, `llm_agent`, `context_builder.py`, `WardrobeRagPipeline`, `skill_registry.py`, and `/api/mcp`**.
  3. Explicitly assert in the test that `context_builder` received filtered wardrobe items (not all 15+ unrelated items), skipped redundant historical images on text-only `followup`, injected `'袖口偏紧'` after `return_arrival`, and injected **zero** `'袖口偏紧'` / voided `SavingRecord` after `undo-return` on a real subsequent `POST /api/consult/analyze` call.

---

### C4 [BLOCKER] — `D:\todo-app\` Business Flow Simulation (§2.1) Lacks Express HTTP LLM-Transport Wiring & Omits `PlanService.resume()` Recovery
- **Evidence**:
  - `D:\todo-app\backend\src\plans\routes.ts:56`: `createPlanRouter` instantiates `new PlanService(todo)` with default `graphOptions = {}` (`createPlanGraph` calls `generateText` via `createDashscopeProvider`).
  - `D:\todo-app\backend\src\chat\service.ts:90-120`: `ChatService.execute()` calls `runAgent()` / `runChatGraph()`, which call `chatTools()` / `chatPlain()` / `chatStream()` in `src/ai/client.ts` (making `fetch` calls to DashScope).
  - Proposal 04 §2.1 claims to test via *"local HTTP Express server (zero external paid calls, deterministic mock LLM responder)"*, yet never specifies how HTTP requests (`POST /api/chat/send`, `POST /api/chat/plans`, `POST /api/chat/plans/:runId/decision`, `POST /api/chat/plans/:runId/resume`, `POST /api/tasks/:id/blocker`, `POST /api/kb/items`, `POST /api/mcp`) inject the deterministic mock LLM responder.
- **Concrete Failure Counterexamples**:
  1. **Bypassing Real HTTP Handlers**: If `business-flow-sim.test.ts` constructs `new PlanService(todo, repo, mockGraphOpts)` and `buildChatContext()` directly (like `eval-goal-agent.ts`), it skips Express auth, `ChatTurnRepo` (`chat_turns` / `chat_tool_effects`), `createPlanRouter` (`canCreatePlan`, `canExecutePlans`, `authorizeAiCall`, `recordAiUsage`), `POST /api/tasks/:id/blocker`, and HTTP `/api/mcp`!
  2. **Missing `PlanService.resume()` Crash-Recovery Verification**: §2.1 Turn 5 only tests `PlanService.start` -> `decide('approve')` -> `blocker` -> `replanRemainingPlan`. It **omits** simulating a mid-write crash during `writeOne` (after 1 task is committed in `plan_task_effects`), asserting `status === 'failed'`, and recovering via **`POST /api/chat/plans/:runId/resume`** (`PlanService.resume()`) + idempotent replay (verifying 0 duplicate rows in `tasks` and `plan_task_effects`).
- **Required Revisions**:
  1. Run `business-flow-sim.test.ts` against a real `createApp(new PostgresRepo(), 'postgres')` HTTP server backed by `isolatedPostgres()` (PGlite), intercepting external DashScope HTTP calls at `globalThis.fetch` (only for `dashscope.aliyuncs.com` URLs, throwing on any unexpected external host) so that **every real Express route, middleware, `ChatService`, `runAgent` / `runChatGraph`, `CP3` compensation, `PlanService`, `PostgresSaver`, and `/api/mcp`** executes end-to-end.
  2. Add an explicit **Crash & Resume Recovery Turn** in §2.1 Turn 5: inject a transient `writeTask` failure after the 1st task commit (or `PLAN_SIM_FAIL_ONCE` test hook / direct DB `plan_runs` state check), verify `status === 'failed'` with partial `plan_task_effects`, call `POST /api/chat/plans/:runId/resume`, verify `status === 'completed'`, all selected tasks created exactly once, and a second `resume` call is a no-op.

---

### C5 [HIGH] — `wardrobe-agent` Release Packaging (`package_release.py` & `test_deploy.py`) Security & Manifest Gaps
- **Evidence**:
  - `wardrobe-agent/deploy/package_release.py:21`: `EXCLUDE_FILES = {".env", ".env.local", ".env.beta"}` only checks exact filename membership (`rel.name in EXCLUDE_FILES`). Compare `backend/tests/test_deploy.py:35` which checks `not list(output.rglob("*.env*"))`.
  - Proposal 04 §3.2 `verify_package(output_zip)` checks `main.py`, `mcp_server.py`, `rag_pipeline.py`, `context_builder.py`, `skill_registry.py`, `miniprogram/app.js`, omitting `backend/app/skills/` markdown files, `backend/app/seed_assets/`, and `docs/evals/*.json`.
- **Concrete Failure Counterexamples**:
  1. **Secret/Artifact Leakage**: A `.env.production`, `.env.bak`, `backend/.env.test`, `*.sqlite3`, `*.log`, `.coverage`, or `.DS_Store` file in the workspace would be silently packed into `build/wardrobe-beta-2.1.zip` because `should_include()` only matches exact `{".env", ".env.local", ".env.beta"}` and `.db`/`.sqlite` suffixes.
  2. **Silent Missing Skills/Data**: If `backend/app/skills/**/*.md` or `docs/evals/ablation-wardrobe-cases.json` is omitted or placed outside `ROOT`, `verify_package()` in §3.2 still returns pass!
  3. **Test Side-Effect Clobbering**: If `test_deploy.py` invokes `package()` without passing `output=tmp_path / "release.zip"`, running `pytest` overwrites the production `build/wardrobe-beta-2.1.zip` artifact.
- **Required Revisions**:
  1. Update `should_include()` in `deploy/package_release.py` to exclude `rel.name.startswith(".env")` / `".env" in rel.name` (matching `*.env*`), plus `*.sqlite3`, `*.log`, `.DS_Store`, `Thumbs.db`, `.coverage`, `.mypy_cache`, `.ruff_cache`, `.vscode`, `.idea`.
  2. Extend `verify_package(output_zip)` to assert: (a) zero `*.env*`, `*.db*`, `*.sqlite*`, `uploads/`, `beta_data/`, `__pycache__/` entries; (b) presence of all 5 `backend/app/skills/*/SKILL.md` files, `backend/app/seed_assets/`, `docs/evals/wardrobe-eval-cases.json`, `docs/evals/ablation-wardrobe-cases.json`, and all new service modules; (c) compute & print SHA256 + file count.
  3. Add `test_package_release()` in `backend/tests/test_deploy.py` targeting `tmp_path / "test-release.zip"` (with a synthetic `.env.prod` and `test.db` probe or manifest check) without mutating `build/wardrobe-beta-2.1.zip` during unit tests.

---

### C6 [HIGH] — Frontend / Miniprogram & `@todo/api-core` API Contract Drift Risks
- **Evidence**:
  - `wardrobe-agent/backend/app/schemas/consult.py:195-210`: `VerdictCard` and all nested models (`WardrobeMatch`, `PkComparison`, `SizeAdvice`, `DeceptionRadarItem`) declare `ConfigDict(extra="forbid")`.
  - `wardrobe-agent/tests/miniprogram.test.js:157-188` asserts exact shapes for `session.candidate_cards[0].category`, `verdict_card.dust_prob`, `verdict_card.evidence_quality`, `verdict_card.suggested_pitfalls`, and `verdict_card.pk_comparison`.
  - `D:\todo-app\packages\api-core\src\types.ts:320-326, 435-441`: `UserMemory` (`{ id, kind, content, confidence, createdAt }`) and `AgentSkillSummary` (`{ id, name, description, triggers, recommendedTools }`), plus `backend/tests/mcp-skills-memory.test.ts:41` (`catalog.length === 4`).
- **Concrete Failure Counterexamples**:
  1. Storing Skill ID, RAG citations, or token telemetry inside `verdict_card_json` in `wardrobe-agent` will immediately raise `ValidationError` (`502 INVALID_MODEL_OUTPUT`) in `llm_agent._chat()` / `VerdictCard` because of `extra="forbid"`, breaking `miniprogram`.
  2. Returning extra unguarded fields or changing `listSkillCatalog()` default length breaks `mcp-skills-memory.test.ts` and TypeScript contracts in `@todo/api-core` / `frontend`.
- **Required Revisions**:
  1. Keep `VerdictCard` (`schemas/consult.py`) and `consult_service._serialize_session()` 100% schema-frozen; any Skill/RAG/Context observability telemetry must go to `ModelCall` / logs / trace headers, never inside `verdict_card_json`.
  2. Add `pnpm --filter @todo/api-core typecheck`, `pnpm --filter frontend typecheck`, and explicit HTTP contract tests for `/api/chat/memories`, `/api/ai/skills`, `/api/chat/send`, `/api/chat/plans` (asserting backward-compatible `UserMemory` & `AgentSkillSummary` fields) to §4 Pre-Merge Gates.

---

### C7 [HIGH] — Cross-Proposal Feature Flag & Env Schema Contradictions (`src/env.ts` & `config.py`)
- **Evidence**:
  - `D:\todo-app\backend\src\env.ts:41-145`: `serverEnvSchema` validates env vars at module import time using `offSwitch = z.literal('off')` and `onOffSwitch = z.enum(['on', 'off']).optional()`.
  - Proposal 04 §3.1 specifies `AI_RAG_MODE` with values `offline_local` / `live_dashscope`, contradicting **Proposal 01 §4.1.C** (`AI_RAG_MODE=live` / `offline`), and neither proposal registers the new flags in `src/env.ts`.
  - `wardrobe-agent/backend/app/config.py` has no `dashscope_api_key`, `rag_live_enabled`, or `adaptive_context_enabled` fields on `Settings`.
- **Concrete Failure Counterexamples**:
  1. Setting `AI_RAG_MODE=live` (per Proposal 01) when code checks `=== 'live_dashscope'` (per Proposal 04) silently routes live evaluation or production requests into offline local hashing!
  2. When `AI_RAG_MODE` is **unset** in production (`NODE_ENV=production` / `VERCEL=1` with user-supplied `dashscope_key_enc`), an ambiguous default either silently disables real DashScope embeddings/rerank in prod or accidentally triggers cloud calls in local scripts.
  3. Reading `settings.dashscope_api_key` or `settings.rag_live_enabled` in `wardrobe-agent` without declaring them in `Settings` (`config.py`) causes `AttributeError`.
- **Required Revisions**:
  1. Unify `AI_RAG_MODE` across Proposals 01 and 04 (`offline_local` | `live_dashscope`, or accept `'offline' | 'offline_local'` and `'live' | 'live_dashscope'` normalized via `resolveRagProviderMode`), register all new flags (`AI_RAG_ROUTER`, `AI_RAG_MODE`, `AI_ADAPTIVE_CONTEXT`, `AI_TRAJECTORY_FEEDBACK`, `MCP_READ_ONLY`, `AI_CONTEXT_BUDGET_TOKENS`) in `D:\todo-app\backend\src\env.ts`, and define explicit resolution precedence: `test / --offline -> offline_local`; `CLI --live --send -> live_dashscope (require key)`; `prod runtime (AI_RAG_MODE unset) -> live_dashscope when resolved apiKey present, else offline_local fallback`.
  2. Add `adaptive_context_enabled: bool = True`, `rag_live_enabled: bool = False`, and `dashscope_api_key: str = Field("", repr=False)` (falling back to `llm_api_key` only when explicitly configured) to `wardrobe-agent/backend/app/config.py`.

---

### C8 [MEDIUM] — Offline CLI Default & `.env` Isolation Guard in `eval-ablation.ts`
- **Evidence**:
  - `D:\todo-app\backend\scripts\eval-goal-agent.ts:276-298` requires explicit `--offline`; omitting `--offline` tries to connect to `PLAN_TEST_DATABASE_URL`!
  - Proposal 04 §1.3 writes *"Runs 100% offline by default (`--offline`, using PGlite...)"*—ambiguous whether running `npx tsx backend/scripts/eval-ablation.ts` *without* `--offline` defaults to offline or fails like `eval-goal-agent.ts`.
- **Concrete Failure Counterexample**:
  - Running `npx tsx backend/scripts/eval-ablation.ts` in CI without `--offline` could fail or attempt a DB/API connection if it mirrors `eval-goal-agent.ts`.
- **Required Revisions**:
  - Enforce **strict offline-by-default** (`const live = process.argv.includes('--live'); const send = process.argv.includes('--send');`): running with **no flags** OR `--offline` runs 100% offline in `isolatedPostgres()` after deleting `DATABASE_URL`, `DATABASE_URL_UNPOOLED`, `POSTGRES_URL_NON_POOLING` (never reading `backend/.env` or `.env.local`). Passing `--live` without `--send`, or `--live --send` without `DASHSCOPE_API_KEY` + `PLAN_TEST_DATABASE_URL` + `PLAN_TEST_DB_CONFIRM=1` (matching `test` DB guard), must fail fast with exit code 1 and a clear error message.


---

## Round 2: Architect Rebuttal & Revised Design

All 8 Critic findings (`C1`–`C8`) are accepted and resolved in `proposals/04_rollout_ablation_simulation_proposal.md` (Round 2):

1. **C1 (Tautological offline scorer & B/C/E confounds)**: **Accepted**. Replaced with a **Blind Context-Conditioned Decision Policy** receiving ONLY `(assembledPrompt, currentQuery, candidatePayload)` (zero DB/gold side-channels), fixed `MAX_CONTEXT_TOKENS = 4000` + separate VL `image_tokens`, enforced **identical Proposal 01 retriever across Group C and Group E**, and expanded the exit-code gate to require `task_success_rate(E) >= max(A,C,D)`, `task_success_rate(E, S3) > task_success_rate(D, S3)`, `personalization_accuracy(E) >= max(A,C)`, `constraint_violation_rate(E) <= min(A,C,D)`, `stale_memory_misuse_rate(E) <= min(C,D)`, and `avg_tokens(E) < avg_tokens(B)`.
2. **C2 (Insufficient dataset scale & missing slices)**: **Accepted**. Expanded both ablation datasets to **`>= 60` stratified adversarial scenarios** covering all 6 mandatory slices (`S1 preference_override`, `S2 expired_or_undone`, `S3 raw_evidence_needle`, `S4 chitchat_or_crud_zero_rag`, `S5 unanswerable_noise_rejection`, `S6 goal_trajectory_feedback / wardrobe_sql_multimodal_gating`) with warmup discard for deterministic P95 measurement.
3. **C3 (`wardrobe-agent` simulation bypassing `llm_agent`/`context_builder`)**: **Accepted**. Fixed `wardrobe-agent/backend/app/routers/wardrobe.py` to resolve `_agent()` dynamically instead of at import time, and moved `test_business_flow_sim.py` to run `TestClient(app)` in isolated **`APP_ENV=beta`** (`BETA_DATA_DIR=tmp_path`, stubbing only WeChat `exchange_code` + OpenAI HTTP transport) so 100% of real routes, `decision_service._immediate()`, `context_builder`, `WardrobeRagPipeline`, `skill_registry`, and `/api/mcp` run end-to-end including `return_arrival -> undo-return -> re-analyze`.
4. **C4 (`todo-app` simulation lacking HTTP transport wiring & `PlanService.resume()`)**: **Accepted**. Wired `business-flow-sim.test.ts` to a real `createApp(new PostgresRepo(), 'postgres')` HTTP server over `isolatedPostgres()`, intercepting only `dashscope.aliyuncs.com` `fetch` calls, and added an explicit mid-write crash -> `failed` -> **`POST /api/chat/plans/:runId/resume`** -> idempotent replay check in Turn 5.
5. **C5 (`package_release.py` secret/manifest gaps & test clobbering)**: **Accepted**. Updated `should_include()` to reject any `.env` prefix/infix (`*.env*`), `*.sqlite3`, `*.log`, `.coverage`, `.DS_Store`, etc.; extended `verify_package()` to assert zero secrets/DBs plus presence of all 7 `SKILL.md` files, `seed_assets/`, `docs/evals/*.json`, and new service modules with SHA256; isolated `test_deploy.py` to `tmp_path`.
6. **C6 (API contract drift on `VerdictCard` & `@todo/api-core`)**: **Accepted**. Kept `VerdictCard` (`extra="forbid"`) and `@todo/api-core` types 100% frozen, routing telemetry strictly to `ModelCall`/logs, and added `@todo/api-core` & `frontend` typecheck + HTTP contract tests to pre-merge gates.
7. **C7 (Cross-proposal env flag mismatches)**: **Accepted**. Unified `AI_RAG_MODE` (`offline_local | live_dashscope`, normalizing `offline`/`live`), registered all new switches in `D:\todo-app\backend\src\env.ts` and `wardrobe-agent/backend/app/config.py`, and defined exact precedence rules.
8. **C8 (Offline CLI default in `eval-ablation.ts`)**: **Accepted**. Enforced strict offline-by-default (`--offline` or no flags -> PGlite 0-cost), requiring `--live --send` + `PLAN_TEST_DATABASE_URL` + `PLAN_TEST_DB_CONFIRM=1` + `DASHSCOPE_API_KEY` for live runs.

---

## Round 2: Critic Re-Audit & Verdict

### Re-Audit of C1–C8 Against Revised Proposal 04 & Target Codebases
- **C1 (Ablation Validity & Blind Scorer)**: **RESOLVED**. Revised §1.1–§1.2 enforces a Blind Context-Conditioned Decision Policy (no DB/expected side-channel), shared `MAX_CONTEXT_TOKENS = 4000` + VL `image_tokens = num_images * 8192` (`metering.py`), Equal-Retriever Invariant across Groups C and E, and complete non-regression exit gates (`task_success_rate(E) >= max(A,C,D)`, `S3` raw-evidence superiority `E > D`, `personalization_accuracy(E) >= max(A,C)`, `constraint_violation_rate(E) <= min(A,C,D)`, `stale_memory_misuse_rate(E) <= min(C,D)`, and `avg_tokens(E) < avg_tokens(B)`).
- **C2 (Stratified Adversarial Dataset Scale)**: **RESOLVED**. Expanded to `>= 60` stratified cases per repo across `S1`–`S6` (`>= 10` per slice) with warmup discard for P95 latency and 95% Wilson CIs.
- **C3 (`wardrobe-agent` Beta-Path Simulation)**: **RESOLVED** (with binding subprocess isolation invariant below). `routers/wardrobe.py` dynamic `_agent()` fix + `APP_ENV=beta` `TestClient(app)` execution exercises real routes, `decision_service._immediate()`, `consult_service`, `llm_agent`, `context_builder.py`, `WardrobeRagPipeline`, `skill_registry.py`, and `/api/mcp` across `return_arrival -> undo-return -> re-consult` and multimodal `followup`.
- **C4 (`D:\todo-app\` Full-Stack HTTP + `PlanService.resume()`)**: **RESOLVED**. `business-flow-sim.test.ts` runs against real `createApp(new PostgresRepo(), 'postgres')` over `isolatedPostgres()`, intercepting only `dashscope.aliyuncs.com` `fetch`, and explicitly verifies mid-write crash recovery via `POST /api/chat/plans/:runId/resume` and idempotent replay.
- **C5 (Release Packaging & Manifest Verification)**: **RESOLVED**. `deploy/package_release.py` excludes all `*.env*`, `*.db*`, `*.sqlite*`, `*.log`, `.coverage`, caches, and runtime dirs; `verify_package()` checks both forbidden secrets/DBs and presence of all 7 `SKILL.md` files, `seed_assets/`, `docs/evals/*.json`, and service modules; `test_deploy.py` isolates output to `tmp_path`.
- **C6 (Frontend/Miniprogram & `@todo/api-core` Contracts)**: **RESOLVED**. `VerdictCard` (`ConfigDict(extra="forbid")`), `_serialize_session()`, `@todo/api-core` types, and `useTasks.ts` remain frozen; `@todo/api-core` and `frontend` typechecks + HTTP contract tests are included in §4 gates.
- **C7 (Cross-Proposal Flags & Config Schemas)**: **RESOLVED**. `AI_RAG_MODE` and all rollout switches are unified and registered in `D:\todo-app\backend\src\env.ts` and `wardrobe-agent/backend/app/config.py`.
- **C8 (Offline Default & `.env` Isolation)**: **RESOLVED**. Both `eval-ablation.ts` and `eval_ablation.py` default to 0-cost offline execution even with zero CLI flags, strip `DATABASE_URL*`, never read `.env`/`.env.local`, and fail fast on invalid `--live` / missing `--send` or missing key/test-DB guards.

### Verdict: **CONVERGED**

### Binding Implementation Invariants
1. **Pytest Process Isolation for `wardrobe-agent` Beta Simulation (`test_business_flow_sim.py`)**: Because `wardrobe-agent/backend/app/database.py` binds `engine` and `SessionLocal` to `settings.database_url` at module import time (and `decision_service.py` imports `engine` directly), `test_business_flow_sim.py` MUST invoke its `APP_ENV=beta` `TestClient(app)` suite in an isolated subprocess (mirroring `backend/tests/test_beta.py` -> `tests/beta_cases.py` with `BETA_DATA_DIR=str(tmp_path)`), ensuring `test_production.py` (`APP_ENV=demo`) never pollutes `settings` or `database.engine` during full `pytest` runs.
2. **Equal-Retriever & Zero-Side-Channel Discipline**: `eval-ablation.ts` and `eval_ablation.py` must pass *only* the arm's rendered context/messages and current query into the Blind Policy function; Group C and Group E must share the exact same Proposal 01 retrieval engine.
3. **Contract & Redline Freeze**: Zero edits to `D:\todo-app\frontend\src\composables\useTasks.ts` (`SHA256 = 1314F0D2E7C39EDCE9EA38ECDD80D5F04B1F34E1C51F704845798AABDCA99E64`), `ALTER TABLE plan_runs` count == `4` (17 tables, 14 indexes), `SunntoCoach` completely read-only, zero `.env` / `.env.local` reads, zero writes to production Neon, and zero paid API calls in default offline test/eval runs.
