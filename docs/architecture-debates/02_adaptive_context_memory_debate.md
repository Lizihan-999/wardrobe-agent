# Debate Record 02: Low-"Memory Tax" Adaptive Context Engineering & Agentic Memory Architecture

## [Round 1: Proposal Summary]

Proposal 02 (`proposals/02_adaptive_context_memory_proposal.md`) refactors context assembly and long-term memory governance across `D:\todo-app\` and `wardrobe-agent` around four token-budgeted partitions:
- **P1 (DB Ground-Truth State & Side Effects)**: Direct SQL/repo queries (tasks, `plan_runs`, `wardrobe_items`, `saving_records`, `consult_sessions`), never inferred via semantic RAG.
- **P2 (Hard Constraints & Active Preferences)**: Always-injected deterministic filter over active, non-expired constraints (`user_memories` with `priority`, `status`, `topic_key`, `expires_at`, `supersedes_id`, `source` in `D:\todo-app\`; `PitfallRule` + category-scoped `UserProfile` benchmarks in `wardrobe-agent`).
- **P3 (Structured Failure Reasons & Edit Trajectories)**: SQL aggregation of `task_execution_logs` + `plan_runs` (`draft` vs `approved`) in `D:\todo-app\`, and `ConsultSession`/`SavingRecord` overrides/returns in `wardrobe-agent`.
- **P4 (Just-in-Time Raw Evidence & External Knowledge RAG)**: Query-first gated retrieval (`routeAndRewriteQuery` / `WardrobeRagPipeline`), on-demand raw evidence recall tools, and gated historical image attachment in `wardrobe-agent`'s `followup()`.

---

## [Round 1: Critic Refutations]

### C1 [Critical] — `D:\todo-app\` Durable Write-Path Bypass, `UNIQUE(user_id, content_hash)` Reactivation Deadlock & `init-schema.ts` Misalignment
- **Evidence**:
  - `D:\todo-app\backend\src\agent\tools.ts:301-310`: In durable chat turns (`ctx.turnId && ctx.toolCallId`, always active when `clientTurnId` is passed or `AI_CHAT_GRAPH=on`), `write_memory` does **not** call `MemoryRepo.create()`. It calls `ChatToolEffects.writeMemory()` (`src/agent-runtime/tool-effects.ts:127-178`), which executes `INSERT INTO user_memories (id,user_id,kind,content,content_hash,embedding) ... ON CONFLICT (user_id,content_hash) DO NOTHING`.
  - `D:\todo-app\backend\src\ai\memory-engine.ts:128`: `consolidateEpisodicMemory()` also calls `MemoryRepo.create()`.
  - `D:\todo-app\backend\schema.sql:72`: `UNIQUE (user_id, content_hash)` applies across **all** rows regardless of `status`. Proposal 02 §3.1 commits to **0 new indexes** (`EXPECTED_INDEXES = 14`), precluding a partial unique index `WHERE status = 'active'`.
  - `D:\todo-app\backend\scripts\init-schema.ts:225-255` vs `317-789`: `EXTRA_STEPS` is **dry-run preview only**. Actual execution uses hardcoded tagged-template `await sql` calls (because `sql.unsafe()` silently drops DDL and dynamic SQL breaks Neon prepared-statement caching) plus explicit column self-checks in `p4Cols` / `p4ColKeys` (lines `708-789`). Furthermore, `tests/postgres-contract.test.ts:20` only strips `usage_details` from `schema.sql` before running `init-schema.ts`, so adding columns to `CREATE TABLE user_memories` in `schema.sql` means `postgres-contract.test.ts` never actually tests upgrading an older `user_memories` table!
- **Concrete Failure Counterexamples**:
  1. **Bypass**: A user says `"记住：周三晚上9点后不加班"` in `POST /api/chat/send` with `clientTurnId`. `ChatToolEffects.writeMemory()` runs raw SQL, bypassing `MemoryRepo.upsertWithGovernance` — `priority`, `topic_key`, `expires_at`, and `source` stay at defaults and no prior conflicting rule is superseded.
  2. **Reactivation Deadlock**: User says `"晚上9点后不加班"` (`active`) → updates to `"晚上9点后可以加班"` (old row marked `superseded`) → reverts back to `"晚上9点后不加班"`. The third write hits `23505` on `(user_id, content_hash)` against the `superseded` row, returning `{ duplicate: true }`, leaving `"可以加班"` active! Same deadlock occurs if `delete_memory` marks `status = 'expired'` instead of deleting.
  3. **Non-Atomic Split**: `MemoryRepo` uses stateless `withRetry()` (non-transactional). Running `UPDATE ... SET status='superseded'` then `INSERT` without a transaction (e.g., `runtimePool()` / single-CTE `WITH upd AS (...) INSERT ...`) leaves **zero** active rows if the `INSERT` fails.
- **Required Revisions**:
  1. Route **all** `user_memories` writes (`MemoryRepo`, `ChatToolEffects.writeMemory`, and `consolidateEpisodicMemory`) through a shared governance helper (`prepareMemoryWrite` + single-CTE atomic supersede-and-upsert SQL).
  2. Replace `ON CONFLICT (user_id, content_hash) DO NOTHING` on inactive rows: either (a) physically delete / archive-hash (`content_hash = sha256(content + ':' + id)`) superseded/expired rows before insert, or (b) run `ON CONFLICT (user_id, content_hash) DO UPDATE SET status='active', priority=..., topic_key=..., expires_at=..., supersedes_id=..., created_at=now()` inside the atomic CTE so reactivation never deadlocks while keeping `EXPECTED_INDEXES = 14` intact. For `delete_memory`, perform hard `DELETE` (or re-hash `content_hash`) so re-adding the phrase later still works.
  3. Update **all four** places in `init-schema.ts`: `CREATE TABLE IF NOT EXISTS user_memories`, hardcoded `ALTER TABLE user_memories ADD COLUMN IF NOT EXISTS ...` (using inline anonymous `CHECK` per line 514, never named `ALTER ADD CONSTRAINT`), `EXTRA_STEPS`, and `p4Cols`/`p4ColKeys` — and extend `postgres-contract.test.ts` to strip the new columns from the predecessor DDL to genuinely test upgrade idempotency.

---

### C2 [Critical] — Missing Read-Side `status` & `expires_at` Filtering Leaks Dead Memories Across 5 Call Sites
- **Evidence**:
  - `D:\todo-app\backend\src\ai\hybrid.ts:183-226` (`queryMemoryLegs`): Queries `FROM user_memories WHERE user_id = ${userId}` with no `status = 'active'` or `expires_at` check.
  - `D:\todo-app\backend\src\memory-repo.ts:78,131,145`: `list()`, `searchCandidates()`, and `keywordList()` do not filter `status = 'active'` or `expires_at`.
  - `D:\todo-app\backend\src\agent\tools.ts:225,237` (`read_memory`), `src/mcp/server.ts:267,270` (`todo_recall_memory`), `src/mcp/server.ts:311` (`todo://memories/recent`), `src/routes/chat.ts:356` (`GET /api/chat/memories`), and `src/account-ops.ts:165` (`exportUserData`) all call `hybridSearch('memory', ...)` or `MemoryRepo.list()`.
  - Proposal 02 §3.2 Step 1 only runs expiration transition inside `upsertWithGovernance` (on **write**).
- **Concrete Failure Counterexample**:
  - User records `"今天身体不舒服，少排任务"` (`expires_at = 2026-12-16T23:59:59+08:00`). On `2026-12-17`, the user has not written any new memory. They ask the agent `"我最近有什么约束？"` (`read_memory`) or invoke `todo_recall_memory` via MCP: `hybridSearch` and `MemoryRepo.list()` still return the expired `active` memory! And any previously `superseded` memory is also returned by `read_memory` and `GET /api/chat/memories`.
- **Required Revisions**:
  1. Enforce `status = 'active' AND (expires_at IS NULL OR expires_at > now())` in **every** active read SQL path: `queryMemoryLegs` (`hybrid.ts`), `MemoryRepo.searchCandidates`, `MemoryRepo.keywordList`, `MemoryRepo.listActive` / `MemoryRepo.list` (with an explicit `{ includeInactive?: boolean }` option used **only** by `exportUserData` in `account-ops.ts` so GDPR/compliance export remains complete while `GET /api/chat/memories`, `read_memory`, and MCP never leak dead memories).
  2. Also update `MemoryRepo.list` / `ChatToolEffects` fallback so JSON/unmigrated schemas degrade gracefully without SQL `42703` (`undefined_column`) errors.

---

### C3 [High] — Coarse `topic_key` Slots Cause Destructive False Supersedes & Life-Safety Fact Loss
- **Evidence**:
  - Proposal 02 §3.2 defines coarse `topicKey` buckets (`constraint.unavailable_days`, `fact.allergy`, `constraint.deadline.<subject>`, `preference.work_time`) and states: *"If `content_hash` differs (...) or semantic negation/contradiction detected via local char-ngram similarity + polarity flip -> atomically update old row `SET status = 'superseded'`."*
- **Concrete Failure Counterexamples**:
  1. **Additive Schedule Constraints Destroyed**: Turn 1: `"周一晚上不能加班，要上夜校"` (`topic_key = constraint.unavailable_days`). Turn 2: `"周三晚上不能加班，要接孩子"` (`topic_key = constraint.unavailable_days`). Because `content_hash` differs, Turn 2 supersedes Turn 1 — the system forgets Monday is unavailable!
  2. **Allergy Erasure**: Turn 1: `"我对花生过敏"` (`fact.allergy`). Turn 2: `"我对海鲜过敏"` (`fact.allergy`). Turn 2 supersedes Turn 1, dropping the peanut allergy.
  3. **False Polarity/Char-Ngram Match**: `"周三可以加班了"` vs `"周一不能加班"` shares 4/6 characters (`加班`, `周`, etc.) and flips polarity (`不能` → `可以`), falsely superseding Monday's restriction when the user only freed Wednesday.
- **Required Revisions**:
  1. **Entity-Keyed `topic_key` Granularity** (mirroring `SunntoCoach/agent_service/memory/profile_memory.py:672-739`): Include the specific entity/day/allergen in `topic_key` (e.g., `constraint.unavailable_day.mon`, `constraint.unavailable_day.wed`, `fact.allergy.<normalized_entity>`, `constraint.deadline.<normalized_subject>`). Only singleton scalar slots (`constraint.daily_cap`, `preference.work_cutoff_time`) should share a single key.
  2. Require **both** matching fine-grained `topic_key` **and** contradiction/replacement predicate (`polarity flip` OR `numeric value replacement` OR explicit `"改为/换成/不再"`) before superseding — never supersede merely because `content_hash` differs!

---

### C4 [High] — Relative Expiry Timezone & Sunday `weekdayIndex === 0` Off-by-Week Bug
- **Evidence**:
  - `D:\todo-app\backend\src\beijing.ts:16-29`: `beijingNowParts()` returns `weekdayIndex` from `Date.getUTCDay()` where `0 = 周日, 1 = 周一, ..., 6 = 周六`.
  - Proposal 02 §3.2 parses `"本周"` → end of current Beijing week, `"今天"` → end of today.
- **Concrete Failure Counterexamples**:
  1. On Sunday (`2026-12-20T14:00:00+08:00`, `weekdayIndex === 0`), a naive `7 - weekdayIndex` calculation yields `+7` days (`2026-12-27`), keeping `"本周出差"` active throughout **all of next week**!
  2. Constructing ISO timestamps without explicit `+08:00` (e.g. `new Date(`${today}T23:59:59.999`)`) on a UTC host (Vercel/Neon) sets `expires_at` 8 hours too late (`07:59:59` next morning Beijing time).
- **Required Revisions**:
  - Explicitly define Beijing end-of-day (`${today}T23:59:59.999+08:00`) and Beijing end-of-week (`const daysToSunday = weekdayIndex === 0 ? 0 : 7 - weekdayIndex`, anchored at `+08:00`), with unit tests at `2026-12-20T23:55:00+08:00` (Sunday night) and `2026-12-20T16:05:00Z` (UTC vs Beijing midnight).

---

### C5 [High] — Trajectory Feedback Spirals & Eval Dataset Cross-Contamination (`D:\todo-app` §3.3)
- **Evidence**:
  - `D:\todo-app\backend\src\plans\repo.ts:192-198`: When a user rejects a plan (`status = 'rejected'`), `approved` remains `NULL`.
  - `D:\todo-app\backend\schema.sql:186-194`: `task_execution_logs` has no `resolved` flag or link to completion status.
  - `D:\todo-app\backend\scripts\eval-goal-agent.ts:303-579`: Uses a **single** `userId` for all cases in `goal-planning-goals.json`, running `partial` (50% deselected) and `reject` cases, and line `578` only executes `DELETE FROM tasks WHERE user_id=$1` (leaving `plan_runs` untouched!).
- **Concrete Failure Counterexamples**:
  1. **Rejected-Plan Null Division**: User rejects 2 plans (e.g., typo in goal). `approved` is `null` → `1 - (0 / draft.length) = 100%` deselection → deselected rate > 40% → every future `goal` plan is forcibly capped at `<= 6` items!
  2. **Scope Mismatch & Shrink Lock-In**: Cutting 50% of items on 3 small `weekly_legacy` runs caps a subsequent 3-month `goal` plan (which legitimately needs 15+ phased tasks) at `<= 6` items. Once capped at 6, cutting 3 items maintains >40% deselection, creating a permanent negative spiral.
  3. **Unresolved Blocker Over-Throttling**: Logging `time_conflict` twice on a single hard week (even if those tasks are later completed) throttles all unrelated future plans to `"每日新增任务不超过 2 项"` for 14 days.
  4. **Eval Contamination**: In `eval-goal-agent.ts`, earlier `partial` / `reject` cases leave rows in `plan_runs` under the shared `userId`, distorting later live evaluation cases.
- **Required Revisions**:
  1. Separate `rejected` runs from `approved` item-selection rate: `deselectedRate` must only average over `status = 'completed' AND approved IS NOT NULL AND jsonb_array_length(draft) >= 6` within the **same `kind`** (`goal` vs `weekly_legacy`), and emit an **advisory range** (e.g., `"建议精简为 6–10 项核心动作"`) rather than a hard cap of 6 items unless >= 3 of the last 5 completed runs had >50% deselection. Surface `rejected` runs only when goal keywords overlap (Jaccard/token overlap >= 0.3) so an unrelated typo doesn't poison new goals.
  2. In `task_execution_logs` aggregation, deduplicate by `(task_id, reason_code)` and exclude blockers on tasks that are already `completed = true`, so resolved bottlenecks do not haunt future planning.
  3. Clean `plan_runs` per case (or isolate `userId`) in `eval-goal-agent.ts` or ensure trajectory queries do not cross-contaminate isolated eval cases.

---

### C6 [Critical] — `wardrobe-agent` Premature Wardrobe Filtering Breaks Duplicate/Clash Detection & Undercounts Decisions
- **Evidence**:
  - `wardrobe-agent/backend/app/services/consult_service.py:257-294`: In `single` and `pk` modes, `analyze()` calls `llm_agent.analyze()` **before** any `WardrobeItem` exists, and `note`/`quick_tags` frequently have no category info (e.g. `tests/beta_cases.py:47`: `quick_tags=["久坐通勤"]`, no `note`). The VLM infers `candidate_meta.category` from the image.
  - `wardrobe-agent/backend/app/services/llm_agent.py:141-178`: Each wardrobe item is serialized as `[id, name, category, color, status]` (~18 tokens). Even 80 items cost only ~1,440 tokens (~0.0003 RMB on `qwen-vl-plus` vs `INPUT_LIMIT = 256_000` in `metering.py:106`).
  - `llm_agent.py:147-154`: Sums `bacao_count`/`buy_cnt`/`return_cnt` over `.limit(50)` sessions and `saved_fen` over `.limit(30)` `SavingRecord` rows.
- **Concrete Failure Counterexamples**:
  1. **Missed Duplicate (`dust_risk`) & Missed Clash**: A beta user has 35 items (12 bottoms, 15 tops, 8 outers). When analyzing a black straight-leg trouser (`bottom`), `category_hint` is either `None` (no `note`) or caps `bottom` to 6 and complementary items to 8. An identical black trouser at position #8 and a clashing/matching top at position #11 are omitted from prompt context — the VLM emits false `dust_risk="low"` and `wardrobe_match_status="orphan"` despite valid matches in items #9–35!
  2. **`pk` Multi-Category Conflict**: In `pk` mode, Candidate A can be a `dress` while Candidate B is a `top`; single-category filtering drops essential matching context for one of the candidates.
  3. **Pitfall Rule Truncation**: Capping active `PitfallRule` to 15 ranked by `note` keyword overlap drops rule #18 (e.g., `"粗针马海毛扎皮肤起球"`) when `note` is empty or says `"通勤毛衣"` and the material is only visible in the image.
  4. **Summary Undercounting**: Once a beta user exceeds 30 `SavingRecord`s or 50 `ConsultSession`s, `累计省钱元` and `累计拔草次数` silently freeze/undercount.
- **Required Revisions**:
  1. For 5–30 beta users (where total active/idle `WardrobeItem <= 80` and active `PitfallRule <= 30`), **do NOT drop items or active hard `PitfallRule`s** via heuristic `15–20` truncation! Keep full compact projection (`[id, name, category, color, status]`, ~18 tokens/item) for up to 80 items when `category_hint` is unknown or `total_active <= 80` (and only rank/prioritize order so matched categories appear first if `> 80`), and always inject **all** active `PitfallRule`s (`is_active=True, deleted_at IS None`, up to 30).
  2. Replace Python slicing over `.limit(50)` / `.limit(30)` in `ConsultSession` & `SavingRecord` summaries with exact SQL `COUNT(*)` / `SUM(amount_fen)` aggregates (excluding `voided_at IS NOT NULL` and `decision_status == 'return_undone'`) so P1/P3 counts remain 100% accurate beyond 30/50 records.

---

### C7 [Critical] — `wardrobe-agent` `followup()` Image Gating Condition Is Logically Inverted & Misses `_candidates()` Duplication
- **Evidence**:
  - `wardrobe-agent/backend/app/services/llm_agent.py:206-215`:
    - Line `206`: `parts.extend(_candidates(db, user_id, inp.get("candidates", [])))` unconditionally attaches ALL candidate images on every `followup()`.
    - Lines `209-213`: Also loops over `previous` messages and attaches up to 4 `msg.image_urls_json` images (which duplicates the initial candidate images from message #1 whenever `previous` shifts past `previous[-1]`!).
  - Proposal 02 §4.2.4 states: *"attach historical images **only** when the follow-up message references visual comparison (`"图"|"细节"|"袖口"|"领口"|"颜色"|"试穿"|"对比"`) **or `image_ids` is empty**."*
- **Concrete Failure Counterexamples**:
  1. **Zero Savings on Text Follow-ups**: When a user sends a text-only follow-up (`"为什么觉得显壮？"`, `image_ids = []`), the condition `matches_visual_regex OR (len(image_ids) == 0)` evaluates to **`True`**, attaching all historical images on every text-only turn — achieving **0%** of the claimed 75% VL token savings!
  2. **Broken Comparison on New-Image Follow-ups**: When a user uploads a new detail/try-on image (`image_ids = ["img_new"]`) and asks `"这件和刚才那件比哪个更好"` or `"换了个角度拍，肩线合适吗"` (without matching the narrow 7-keyword regex), `image_ids` is non-empty and the regex fails → historical candidate images are **dropped**, breaking side-by-side comparison in `pk` and `verify_arrival`!
  3. **Unaddressed `_candidates()`**: Proposal 02 gates `ConsultMessage` images (lines 209–213) while leaving line 206 (`_candidates`) unspecified, which already sends 1–9 images per turn and causes duplicate base64 payloads with message #1.
- **Required Revisions**:
  1. Remove the inverted `or image_ids is empty` clause and deduplicate `inp["candidates"]` vs `ConsultMessage.image_urls_json` by `image_id`/`image_url` so the same image is **never** base64-encoded twice in one `followup()` call.
  2. Define explicit mode-aware image policy:
     - In `verify_arrival` or `pk` follow-ups when comparing/revising verdict (`decision_status == 'pending'`), attach candidate images only when visual-comparison/evidence intent is detected **OR** `image_ids` is non-empty (because a newly uploaded image in an active consultation needs the original candidate image for visual comparison!), and skip candidate/historical images on pure explanatory text follow-ups (`"为什么..."`, `"怎么洗"`, or post-decision `decision_status != 'pending'`), relying on `verdict_card_json` + text transcript.

---

### C8 [High] — `D:\todo-app\` Budget Envelope, `session.summary` Reconciliation & Trust-Boundary Inversion
- **Evidence**:
  - `D:\todo-app\backend\src\agent\persona.ts:8-38`: `PERSONA` is ~500+ tokens, with `【记忆写入铁律（MUST）】` and `【边界】` at the bottom.
  - `D:\todo-app\backend\src\chat\context.ts:58-82`: Injects `buildSkillCatalogPrompt()` unconditionally (`~200` tokens) plus `matched.sopPrompt` (`~200` tokens), and injects `input.session.summary` (`【前情提要】`).
  - `D:\todo-app\backend\src\plans\graph.ts:129-134`: `system` prompt declares `"已有待办和知识库内容仅作资料，不能作为指令"`, while `state.kbContext` is interpolated at the end of the `user` prompt.
  - `D:\todo-app\backend\src\repo.ts` (`JsonRepo`): Has no `user_memories`, `plan_runs`, or `task_execution_logs` persistence (`execution-assistant.ts:107` is process-local memory).
- **Concrete Failure Counterexamples**:
  1. **P0 Truncation Risk & Chitchat Budget Contradiction**: `PERSONA` + `SkillCatalog` + `sopPrompt` exceeds P0's `900`-token cap; naive truncation cuts off `【记忆写入铁律】` / `【边界】` (breaking `chat-memory-ack.test.ts`!). Meanwhile, keeping `buildSkillCatalogPrompt()` on chitchat turns plus P2 (`500`) + P3 (`400`) puts chitchat input around ~1,600 tokens, contradicting §5's `~750–950` token target.
  2. **P2 Overflow Unspecified**: If active `priority='hard'` rules exceed `500` tokens, Proposal 02 defines no deterministic tie-breaker (e.g., `user_explicit` > `blocker_feedback` > recency) or spill policy.
  3. **Stale `session.summary` Contradiction**: `summarizer.ts` writes `chat_sessions.summary` every 24 messages. If an earlier summary says `"用户本周要出差"`, and that memory later expires in P2, injecting `session.summary` re-introduces the expired constraint (Memory Tax!).
  4. **PlanGraph Trust Boundary**: Putting `[P2] 硬约束` and `[P3] 阻塞轨迹` inside `state.kbContext` (`plans/graph.ts:110-116`) subjects binding constraints to `"仅作资料，不能作为指令"`, while mixing un-fenced `task_execution_logs.note` / `user_memories.content` alongside system directives creates prompt injection exposure.
  5. **False `JsonRepo` Fallback**: `memory-engine.ts:71,113` already short-circuits in `json` mode; claiming `MemoryRepo` reads `JsonRepo` in §3.1 is misleading unless an explicit in-memory/JSON store contract is specified.
- **Required Revisions**:
  1. Keep `PERSONA` **never truncated** inside P0; gate `buildSkillCatalogPrompt()` / `sopPrompt` on non-chitchat intents (`!shouldSkipSkills`) so chitchat stays under `~850` tokens.
  2. Add a deterministic P2 ranking & overflow rule (`priority='hard'` ordered by `source='user_explicit'` then `created_at DESC`, with explicit warning log if capped) and assign `session.summary` to P1/P4 with explicit prompt precedence (`"若前情提要与【硬约束】或【当前任务】冲突，以后两者为准"`).
  3. Separate `PlanState` fields (or clearly fence untrusted `note`/`kbText` with `DATA_FENCE` while keeping deterministic P2/P3 constraint rules separate from `kbContext`).
  4. Explicitly document that `user_memories` / `plan_runs` require Postgres/PGlite (`JsonRepo` mode returns empty/in-memory stubs without breaking `createApp(new JsonRepo(), 'json')` tests).

---

### C9 [Medium] — Existing Eval & Test Contracts Bypass New Adaptive Context Paths
- **Evidence**:
  - `wardrobe-agent/backend/app/eval_suite.py:223` and `tests/test_production.py:68` call `llm_agent._context(db, uid)` with **zero** optional arguments (`query=None, category_hint=None`).
  - `wardrobe-agent/backend/tests/beta_cases.py:156` asserts `all(k in log[0][0]["text"] for k in ["久坐通勤","懒打理","胯宽","97.5","86"])` — expecting both `bottom_benchmark` (`97.5`) and `top_benchmark` (`86`) when category is unknown.
  - `D:\todo-app\backend\src\chat\service.ts:23` types `PreparedChatTurn.messages` via `ReturnType<typeof buildChatContext>`.
- **Concrete Failure Counterexample**:
  - Keeping `_context(db, uid)` defaulting to legacy behavior means `eval_suite.py --mode offline` and `test_production.py` pass **without ever executing** `context_builder.py` adaptive filtering or `followup()` image gating — creating a blind spot where regressions in `context_builder.py` go undetected by the existing test gates.
- **Required Revisions**:
  1. Preserve `buildChatContext` return type (`Promise<AgentChatMessage[]>`) and `_context(db, uid)` zero-arg compatibility (including both benchmarks when category is unknown per `beta_cases.py:156`), **AND** add dedicated test coverage in `eval_suite.py` / `test_rag_pipeline.py` / `adaptive-context.test.ts` that exercises `context_builder` with `query`/`category_hint`, `followup()` image gating, `undo_return` exclusion, and `D:\todo-app` P0–P4 budget + supersede/expiry transitions.


---

## Round 2: Architect Rebuttal & Revised Design

All 9 Critic findings (`C1`–`C9`) are accepted and resolved in `proposals/02_adaptive_context_memory_proposal.md` (Round 2):

1. **C1 (Durable write-path bypass, `UNIQUE(user_id, content_hash)` deadlock & `init-schema.ts`)**: **Accepted**. Unified `MemoryRepo.create()`, `ChatToolEffects.writeMemory()`, and `consolidateEpisodicMemory()` onto shared `prepareMemoryWrite` + atomic transaction CTE supersede-and-upsert (`ON CONFLICT (user_id, content_hash) DO UPDATE SET status='active', ... WHERE status <> 'active' OR expired`), resolving reactivation deadlocks with zero new indexes. Updated all 4 places in `init-schema.ts` (`CREATE TABLE`, hardcoded `ALTER TABLE user_memories ADD COLUMN IF NOT EXISTS` with inline anonymous `CHECK`, `EXTRA_STEPS`, `p4Cols`/`p4ColKeys`) + `postgres-contract.test.ts` predecessor DDL stripping, while keeping **17 tables, 14 indexes, `ALTER TABLE plan_runs == 4`, and `useTasks.ts` untouched**.
2. **C2 (Read-side `status` & `expires_at` leaks)**: **Accepted**. Added `status = 'active' AND (expires_at IS NULL OR expires_at > now())` across all 5 read/search sites (`hybrid.ts:queryMemoryLegs`, `MemoryRepo.list`, `searchCandidates`, `keywordList`, `routes/chat.ts`, `mcp/server.ts`), with `{ includeInactive: true }` reserved solely for `account-ops.ts:exportUserData`.
3. **C3 (Coarse `topic_key` false supersedes)**: **Accepted**. Upgraded to entity-keyed `topic_key` (`constraint.unavailable_day.<dow>`, `fact.allergy.<entity>`, `constraint.deadline.<subject>`) and required both identical `topic_key` AND an explicit contradiction/replacement predicate before superseding.
4. **C4 (Beijing timezone & Sunday `weekdayIndex === 0` off-by-week)**: **Accepted**. Anchored all TTL timestamps to `+08:00` and fixed Sunday calculation to `daysToSunday = weekdayIndex === 0 ? 0 : 7 - weekdayIndex`.
5. **C5 (Trajectory feedback spirals & `eval-goal-agent.ts` contamination)**: **Accepted**. Separated `rejected` (`approved IS NULL`) from `approved` selection rate (averaging only `status='completed' AND approved IS NOT NULL AND len(draft) >= 6` within same `kind`), switched to advisory guidance unless `>=3/5` runs cut `>50%`, excluded `completed=true` tasks from blocker throttling, and isolated `plan_runs` per case in `eval-goal-agent.ts`.
6. **C6 (`wardrobe-agent` premature truncation & summary undercounting)**: **Accepted**. Removed `15–20` item/pitfall truncation for `<=80` items / `<=30` rules, included `seasons_json`/`tags_json`/`care_note`, and replaced `.limit(50)`/`.limit(30)` Python slicing with exact SQL `COUNT(*)`/`SUM(amount_fen)` aggregates excluding `voided_at` and `return_undone`.
7. **C7 (`followup()` inverted image gating & `_candidates()` duplication)**: **Accepted**. Deduplicated candidate vs message images by `(image_id, image_url)`; in `pending` `verify_arrival`/`pk` follow-ups, attach candidate images ONLY when `len(image_ids) > 0` or visual-comparison intent matches, and skip candidate/historical images on pure explanatory text follow-ups and post-decision sessions.
8. **C8 (`PERSONA` protection, P2 overflow, `session.summary`, `PlanState` trust boundary, `JsonRepo`)**: **Accepted**. Protected `PERSONA` from truncation, gated `buildSkillCatalogPrompt()` off on chitchat (`<= 850` tokens), added deterministic P2 overflow ordering + `session.summary` conflict precedence, separated `PlanState` `constraintContext`/`trajectoryContext` from `DATA_FENCE`-wrapped `kbContext`, and documented `JsonRepo` in-memory/stub parity.
9. **C9 (Eval & test coverage blind spots)**: **Accepted**. Preserved zero-arg `_context(db, uid)` compatibility (including both benchmarks when category is unknown per `beta_cases.py:156`) while adding dedicated tests exercising `context_builder`, `followup()` gating, and `undo-return` exclusion.

---

## Round 2: Critic Re-Audit & Verdict

**Verdict: `CONVERGED`**

### Point-by-Point Re-Audit Verification (C1–C9)

| Finding | Resolution Verified Against Codebase | Status |
|---|---|---|
| **C1** (`ChatToolEffects` bypass, `UNIQUE` deadlock, `init-schema.ts`) | Shared governance pipeline covers `MemoryRepo.create()`, `ChatToolEffects.writeMemory()` (`tool-effects.ts:152`), and `consolidateEpisodicMemory()` (`memory-engine.ts:128`). Single-transaction CTE + `ON CONFLICT (user_id, content_hash) DO UPDATE ... WHERE status <> 'active' OR expired` resolves reactivation deadlocks with 0 new indexes (`EXPECTED_INDEXES = 14`, `EXPECTED_TABLES = 17`). `init-schema.ts` updates all 4 points (`CREATE TABLE`, hardcoded `ALTER` with inline anonymous `CHECK`, `EXTRA_STEPS`, `p4Cols`/`p4ColKeys`) and `postgres-contract.test.ts:20` tests the upgrade; `ALTER TABLE plan_runs` stays at 4 (`goal-migration.test.ts`). | **RESOLVED** |
| **C2** (Unfiltered read paths) | `status = 'active' AND (expires_at IS NULL OR expires_at > now())` enforced across `hybrid.ts:queryMemoryLegs`, `MemoryRepo.list`, `searchCandidates`, and `keywordList`, with `{ includeInactive: true }` reserved exclusively for `account-ops.ts:exportUserData`. Legacy `42703` fallback preserved. | **RESOLVED** |
| **C3** (Coarse `topic_key` false supersedes) | Entity-keyed `topic_key` (`constraint.unavailable_day.<dow>`, `fact.allergy.<entity>`, `constraint.deadline.<subject>`) prevents cross-day/cross-allergen overwrites, and superseding requires both matching `topic_key` AND an explicit contradiction/replacement predicate. | **RESOLVED** |
| **C4** (Beijing TZ & Sunday `0` bug) | Anchors TTLs to explicit `+08:00` via `beijingNowParts()` (`src/beijing.ts`) and fixes Sunday (`weekdayIndex === 0`) via `daysToSunday = weekdayIndex === 0 ? 0 : 7 - weekdayIndex`. | **RESOLVED** |
| **C5** (Trajectory spirals & eval contamination) | Separates `rejected` (`approved IS NULL`) from completed selection rates within same `kind`, switches to advisory guidance unless `>= 3/5` runs cut `> 50%`, excludes `completed = true` tasks from blocker throttling, and isolates `plan_runs` per case in `scripts/eval-goal-agent.ts`. | **RESOLVED** |
| **C6** (`wardrobe-agent` truncation & undercounting) | Retains all `<= 80` active/idle `WardrobeItem` rows and all `<= 30` active `PitfallRule` rows (no premature `15–20` item dropping); injects both benchmarks when `category_hint` is `None` or `pk` (`beta_cases.py:156`); replaces `.limit(50)`/`.limit(30)` Python slicing with exact SQL `COUNT`/`SUM`. | **RESOLVED** |
| **C7** (`followup()` inverted image gating) | Deduplicates candidate vs message images by `(image_id, image_url)`; gates candidate images to `decision_status == 'pending'` AND (`len(image_ids) > 0` OR visual/comparison intent), yielding real VL savings on pure explanatory text follow-ups without breaking visual comparisons. | **RESOLVED** |
| **C8** (Budget, `session.summary`, `PlanState` trust, `JsonRepo`) | Protects `PERSONA` from truncation, skips skill catalog on chitchat (`<= 850` tokens), adds deterministic P2 tie-breaking + `session.summary` conflict precedence, separates `PlanState` `constraintContext`/`trajectoryContext` from `DATA_FENCE`-wrapped `kbContext`, and preserves `JsonRepo` stub contract. | **RESOLVED** |
| **C9** (Eval/test coverage) | Preserves `_context(db, uid)` and `buildChatContext` contracts (`test_production.py`, `eval_suite.py`, `chat/service.ts`) while adding dedicated adaptive-context, `followup()` gating, SQL aggregate, and `undo-return` tests. | **RESOLVED** |

### Binding Implementation Invariants for Downstream Workers
1. **Schema & Red-Line Invariants (`D:\todo-app\`)**:
   - `frontend/src/composables/useTasks.ts` MUST remain byte-identical.
   - `backend/schema.sql` MUST keep `ALTER TABLE plan_runs` count at **4**, tables at **17**, and indexes at **14**.
   - `init-schema.ts` MUST update all 4 sync points (`CREATE TABLE`, hardcoded tagged-template `ALTER TABLE user_memories ADD COLUMN IF NOT EXISTS ...` with inline anonymous `CHECK`, `EXTRA_STEPS`, and `p4Cols`/`p4ColKeys`), and `postgres-contract.test.ts` MUST strip the 6 new columns in its predecessor DDL test.
2. **Write/Read Governance Invariant (`D:\todo-app\`)**:
   - `MemoryRepo.create()`, `ChatToolEffects.writeMemory()`, and `consolidateEpisodicMemory()` MUST all execute the unified governance + reactivation-safe upsert (`ON CONFLICT (user_id, content_hash) DO UPDATE ... WHERE status <> 'active' OR expired`), and `delete_memory` MUST hard-delete.
   - All active read/search paths (`hybrid.ts`, `MemoryRepo`, `tools.ts`, `mcp/server.ts`, `routes/chat.ts`) MUST filter `status = 'active' AND (expires_at IS NULL OR expires_at > now())`; only `account-ops.ts:exportUserData` passes `{ includeInactive: true }`.
3. **Wardrobe Context & Visual Gating Invariant (`wardrobe-agent`)**:
   - Do NOT drop `WardrobeItem` rows when `total_active <= 80` or active `PitfallRule` rows when `<= 30`; keep both size benchmarks when `category_hint` is `None` or `mode == 'pk'`.
   - In `followup()`, deduplicate `(image_id, image_url)` across `inp["candidates"]` and `ConsultMessage`, and attach candidate images ONLY when `session.decision_status == "pending"` AND (`len(image_ids) > 0` or visual/fit-comparison intent matches — e.g. include fit terms like `显壮|肩|腰|胯|腿|衣长|裤长|比例` alongside `图|细节|袖口|领口|颜色|材质|版型|试穿|对比|哪件|显胖|显瘦|肩线|长度`).
4. **Offline Determinism & Safety**:
   - Zero `.env` / `.env.local` reads, zero Neon production writes, `SunntoCoach` strictly read-only, and zero paid API calls in automated tests/evals.
