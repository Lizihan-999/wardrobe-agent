# Debate Record 01: Full RAG Pipeline & Cloud-Edge Collaborative Retrieval

**Proposal Reviewed**: `proposals/01_rag_pipeline_proposal.md` (Round 1)
**Reviewer Role**: Independent Architecture Critic & Adversarial Reviewer
**Scope**: `D:\todo-app\` (TypeScript / Express / pgvector / PGlite), `wardrobe-agent` (Python / FastAPI / SQLite), `SunntoCoach` (read-only reference)

---

## [Round 1: Proposal Summary]

Proposal 01 introduces a unified 5-stage collaborative RAG pipeline across `D:\todo-app\` and `wardrobe-agent`:
1. **Stage 1 (Intent Routing & Gating)**: `rag-router.ts` (`skip_chitchat`, `skip_pure_crud`, `task_planning`, `memory_recall`, `knowledge_qa`) and `WardrobeRagPipeline.route_query` gate out low-value turns and extract SQL filters.
2. **Stage 2 (Semantic Query Rewriting)**: Filler stripping, Han 2–4-gram segmentation (`MAX_KEYWORDS = 10` / `12`), and domain synonym expansion (`_SEMANTIC_ALIASES`).
3. **Stage 3 (Multi-Leg Retrieval)**: Lexical leg (Char N-gram TF-IDF + BM25) + Vector leg (online DashScope `text-embedding-v4` 1024-d with int8/binary quantization; offline/degraded `localDeterministicEmbed` 1024-d hash-quantized projection vector) + SQL structured filters.
4. **Stage 4 (RRF Fusion & Calibration)**: `rrfMerge(k=60)` with distance/relevance gating to reject unanswerable queries.
5. **Stage 5 (Two-Tier Rerank & Excerpt Assembly)**: Online DashScope `gte-rerank-v2` vs offline `localRerank`, followed by `rag-context.ts` `selectRelevantExcerpt` (`<=300` chars).

It also adds `--offline` / `--live --send` parity to `eval-rag.ts` and replaces `wardrobe-agent`'s `_context()` wardrobe dump with filtered top-K retrieval.

---

## [Round 1: Critic Refutations]

### C1. `localDeterministicEmbed` Provides Zero Semantic Recall, Corrupts `pgvector` Spaces on Degradation, and Degrades Exact TF-IDF via Hash Collisions + Quantization Loss
- **Severity**: `CRITICAL`
- **Target**: `backend/src/ai/local-retrieval.ts` (`localDeterministicEmbed`, `quantizeVector`), Stage 3 Leg B ("Offline/Degraded"), `hybrid.ts` (`HYBRID_DIST_MAX = 0.6`).
- **Technical Diagnosis & Concrete Failure Counterexamples**:
  1. **Zero Semantic Recall & Disguised Bag-of-Ngrams**: Feature hashing char n-grams into 1024-d floats does not learn distributional semantics. In `D:\todo-app\docs\evals\rag-holdout-queries.json`, queries such as `"加班吃饭可以报销多少？"` (target: `meal`, `"工作餐报销规定"`) or `"代码库里能放生产凭据吗？"` (target: `secrets`, `"生产密钥管理"`) share almost no non-generic char n-grams (`"报销"` is shared with `transport` repeated 8×; `"凭据"` vs `"密钥"` has 0 overlap). Unless aliases are leaked from the holdout set into `_SEMANTIC_ALIASES`, hash projection gives **no semantic recall gain** over sparse TF-IDF—it only adds **hash collisions** across 1024 buckets.
  2. **Hash Collisions + Quantization Hurt Precision**: `SunntoCoach/agent_service/memory/text_similarity.py` computes *exact* sparse char n-gram TF-IDF dot products with zero collisions. Projecting ~40 n-grams into 1024 dense buckets and applying `int8` or 1-bit `binary` sign quantization collapses IDF magnitude differences and compounds collision noise with quantization error (e.g., unanswerable query `"员工停车费报销标准是多少？"` colliding with `"交通费报销规定"` / `"差旅住宿标准"`).
  3. **Catastrophic Vector-Space Mismatch in `pgvector`**: `D:\todo-app\backend\schema.sql` (`kb_items.embedding vector(1024)` and `user_memories.embedding vector(1024)`) stores **DashScope `text-embedding-v4`** embeddings in live/staging DBs. Proposal 01 routes degraded/offline queries to `localDeterministicEmbed` as Leg B. Executing `embedding <=> ${localHashVec}::vector` against rows embedded by `text-embedding-v4` compares vectors from **two orthogonal spaces**, producing random cosine distances (~1.0) and silently breaking Leg B! Moreover, `HYBRID_DIST_MAX = 0.6` (`hybrid.ts:36`) is calibrated to `text-embedding-v4`, not feature-hashed n-grams.
- **Required Architectural Revisions**:
  1. **Eliminate `localDeterministicEmbed` from production/degraded vector queries and `pgvector` SQL**: In `offline_local` or DashScope-degraded mode, set `vecLiteral = null` (disable Leg B vector query in `pgvector`) and perform pure **exact sparse Char N-gram TF-IDF + BM25** (mirroring `SunntoCoach/text_similarity.py`) over SQL/in-memory candidates. Never query DashScope-populated `vector(1024)` columns with hash vectors.
  2. **Apply `quantizeVector` (`int8` / `binary`) strictly to real DashScope `text-embedding-v4` vectors**: Use `int8` (4× compression) / `binary` (128B Hamming pre-filter) exclusively on genuine `text-embedding-v4` embeddings stored in bounded in-memory LRU caches or `JsonRepo`/SQLite caches—never on hash projections.
  3. **Fix cache bound**: Bound the `Map<string, QuantizedVector>` cache proposed in Section 4.1.B with an explicit `MAX_QUANTIZED_CACHE_ENTRIES` cap (e.g., 2048) and FIFO/LRU eviction so long-lived server processes cannot leak unbounded memory.

---

### C2. Intent Gating (`skip_chitchat`, `skip_pure_crud`) Breaks on Mixed Turns, Implicit Constraint Queries, and Non-Chat Callers
- **Severity**: `HIGH`
- **Target**: `backend/src/ai/rag-router.ts` (`RagIntent`, `routeAndRewriteQuery`), `backend/src/chat/context.ts`, `backend/src/routes/ai.ts`.
- **Concrete Failure Counterexamples**:
  1. **Greeting + KB/Task Query**: `"早上好，帮我看看上周那个报销单的截止日期是什么时候？"` starts with chitchat `"早上好"` and filler `"帮我看看"` (note Stage 2 strips fillers *after* Stage 1!). Naive intent classification as `skip_chitchat` suppresses KB retrieval, returning `[]` and causing the assistant to miss the reimbursement deadline.
  2. **CRUD + Memory Recall Mixed Turn**: `"把买牛奶标为完成，顺便问下我之前记的牛奶过敏偏好还在吗"` contains a clear CRUD directive (`"把...标为完成"`). Classifying it as `skip_pure_crud` disables `shouldRetrieveMemory`, omitting the allergy preference from context.
  3. **CRUD with Implicit Policy/Constraint Dependency**: `"帮我建一个明天去上海出差订酒店的任务"` looks like pure task creation, yet requires KB policy (`"北京、上海等一线城市的住宿费每晚不得超过650元"`) and user travel preferences.
  4. **`routes/ai.ts:/rank` False Skip**: `routes/ai.ts:302-307` passes concatenated task titles (`rankQuery = candidates.slice(0,10).map(t => t.title).join('；')`) into `fetchRelevantContext()`. If a user's top tasks are `"买牛奶"` or `"联系老王"`, default `routeAndRewriteQuery` without `mode: 'rank'` bypasses KB injection.
- **Required Architectural Revisions**:
  1. **Clause-Level Negative-Guard Gating**: `skip_chitchat` / `skip_pure_crud` may ONLY trigger after stripping leading greeting/politeness prefixes when **all** of the following hold: (a) single short clause (`<= 24` chars after strip, no clause separators `顺便|另外|还有|而且|同时|[，,；;]`), (b) zero question marks (`?|？`) and zero interrogative/recall tokens (`什么|多少|哪|几|怎么|为什么|是否|还在吗|记得|之前|规定|标准|截止`), and (c) exact match to a pure greeting or pure single-action CRUD pattern. Any mixed or ambiguous turn defaults to retrieving.
  2. **Explicit Mode Bypass**: `opts.mode === 'rank' | 'parse_text' | 'plan'` must bypass `skip_chitchat` and `skip_pure_crud`.
  3. **Tool-Fallback Preservation**: Even when pre-injection is skipped, `chat/graph.ts` must keep `search_knowledge` and `read_memory` tools available so the LLM can still recover on subtle mixed turns.

---

### C3. `wardrobe-agent` RAG Targets the Wrong Entity (`WardrobeItem` <100 Rows) and Relies on `candidate_meta` Before It Exists
- **Severity**: `HIGH`
- **Target**: `wardrobe-agent/backend/app/services/rag_pipeline.py`, `services/llm_agent.py:_context()`.
- **Concrete Failure Counterexamples & Codebase Contradictions**:
  1. **`candidate_meta` Does Not Exist at Stage 1**: Proposal 01 defines `route_query(self, mode, note, quick_tags, candidate_meta)`. In `wardrobe-agent/backend/app/schemas/consult.py` (`AnalyzeRequest`, `CandidateIn`), incoming requests only carry `image_ids`, `note` (often `""`), and `quick_tags`. `candidate_meta` is **synthesized by the VLM** in `llm_agent.Card` (`consult_service.py:316`), *after* `_context()` runs! Thus Stage 1 cannot extract `category`/`color` filters from `candidate_meta` when images have empty `note`.
  2. **Text-RAG on `WardrobeItem` Breaks Cross-Category Matching & `clash_item_ids`**: In `consult_service.py:_sanitize_wardrobe_match()` (lines 64–90), the VLM must return BOTH complementary `matched_item_ids` and redundant `clash_item_ids`. If a user uploads a `"法式白色针织开衫"` (or a photo with `note=""`), a text BM25/vector search against `WardrobeItem` assigns **0.0 similarity** to `"深蓝高腰直筒牛仔裤"` (`bottom`), pruning it out of `_context()`! The VLM then sees missing bottoms and falsely outputs `wardrobe_match_status = "orphan"` or misses wardrobe clashes.
  3. **Misplaced Complexity vs Real Gaps**: For 5–30 beta users (<100 `WardrobeItem` rows), `[id, name, category, color, seasons, tags, status]` is ~1–1.5K tokens—well within budget via deterministic SQL filtering. Meanwhile, `llm_agent.py:_context()` currently **drops** `WardrobeItem.seasons_json`, `tags_json`, `care_note`, and ignores `ConsultSession` verdicts (`bacao`, `bought`, `rescued`, `decluttered`), `deception_radar`, and `ConsultMessage` follow-ups.
- **Required Architectural Revisions**:
  1. **Keep `WardrobeItem` on Deterministic SQL + Category-Complementary Stratification**: Do NOT apply text/vector top-K RAG pruning to `WardrobeItem` for `<100` items. Inject active/idle items deterministically (if `>60` items, apply SQL category stratification keeping complementary categories + same-category clash candidates), and include `seasons_json`, `tags_json`, and `care_note`.
  2. **Aim `WardrobeRagPipeline` at High-Value Unstructured/Longitudinal Corpora**: Target (a) `ConsultSession` + `ConsultMessage` + `SavingRecord` (past verdicts, return/bacao lessons, follow-up objections), (b) `PitfallRule` (pin core active rules, retrieve additional historical/long-tail rules by query), and (c) a Clothing/Fabric/Fit Domain Knowledge Base (paralleling `SunntoCoach/coach/coaching_kb.py`).

---

### C4. `NODE_ENV === 'test'` Blanket Offline Override Breaks `eval-rag.ts --live --send` and Existing `fetch`-Mocked Tests
- **Severity**: `CRITICAL`
- **Target**: `backend/src/ai/rag-policy.ts` (`resolveRagProviderMode`), `backend/scripts/eval-rag.ts`, `backend/tests/postgres-contract.test.ts`, `backend/tests/production-readiness.test.ts`.
- **Technical Diagnosis & Concrete Failure Counterexamples**:
  1. **`eval-rag.ts` Sets `NODE_ENV = 'test'`**: Look at `D:\todo-app\backend\scripts\eval-rag.ts:43`: `process.env.NODE_ENV = 'test';` is set unconditionally *before* importing `hybridSearch`, even when running live DashScope evaluations! Under Proposal 01 Section 4.1.C (*"In `NODE_ENV === 'test'` or `--offline` ... never invoke `fetch(.../embeddings)`"*), `eval-rag.ts --live --send` would silently short-circuit to `offline_local` and never hit DashScope!
  2. **Breaks `globalThis.fetch` Mocks in Existing Tests**: `postgres-contract.test.ts:294` and `production-readiness.test.ts:97` run under `NODE_ENV=test` and explicitly mock `globalThis.fetch` to intercept `/embeddings` and verify DashScope payload/response handling. Unconditionally blocking `fetch` when `NODE_ENV === 'test'` breaks unit/contract testability of the live DashScope path!
- **Required Architectural Revisions**:
  1. **Never bind `offline_local` implicitly to `NODE_ENV === 'test'`**: Resolve `RagProviderMode` strictly from explicit policy inputs: CLI/call options (`{ live, send }`), `AI_RAG_MODE` (`'offline' | 'live'`), and `AI_LIVE_EMBED` (`'on' | 'off'`). Tests that want offline deterministic mode pass `{ mode: 'offline_local' }` or set `AI_RAG_MODE=offline` (never overloading `NODE_ENV === 'test'`).
  2. **Preserve `globalThis.fetch` Interceptability**: When `mode === 'live_dashscope'`, `hybridSearch` and `rerank` must continue calling `fetch` normally so `postgres-contract.test.ts` and `production-readiness.test.ts` remain 100% compatible.

---

### C5. Missing-Key Validation Conflicts with Existing `402 AI_KEY_REQUIRED` Contract, BYOK Isolation, `env.ts` Zod Schema, and `hybrid.ts` Silent-Swallow Pipeline
- **Severity**: `HIGH`
- **Target**: `backend/src/ai/rag-policy.ts`, `backend/src/ai/hybrid.ts`, `backend/src/ai/rerank.ts`, `backend/src/env.ts`, `wardrobe-agent/backend/app/config.py`.
- **Concrete Failure Counterexamples**:
  1. **HTTP Status Code Contract Drift (`400` vs `402`)**: Proposal 01 Section 4.1.C specifies throwing `AI_KEY_REQUIRED` with `status: 400`. Existing `D:\todo-app\backend\src\ai\user-key.ts:24-27` and `routes/kb.ts:62` define `AI_KEY_REQUIRED` as **`status: 402`** (`400` is reserved for `AI_KEY_INVALID`!). Frontend error handling depends on `402` vs `400`.
  2. **Silent Error Swallowing in `hybrid.ts` / `knowledge.ts` / `rerank.ts`**: `hybrid.ts:239` (`catch {}`), `hybrid.ts:304` (`firstSuccess` catches all errors), `knowledge.ts:45` (`catch { return ''; }`), and `rerank.ts:152` (`catch { return null; }`) currently swallow *all* errors. Proposal 01 does not define propagation rules for `AI_KEY_REQUIRED` when `AI_LIVE_EMBED=on` or `AI_RAG_MODE=live` is explicitly enabled—without an explicit rethrow guard (`if (err.code === 'AI_KEY_REQUIRED' && strictLive) throw err`), missing-key validation would be silently swallowed into offline fallback!
  3. **BYOK vs `DASHSCOPE_API_KEY` Confusion & Unregistered `env.ts` Switches**: In `todo-app`, runtime requests use **per-user BYOK keys** (`apiKey` passed from `resolveUserKey`), not `process.env.DASHSCOPE_API_KEY`. Checking `DASHSCOPE_API_KEY` inside `resolveRagProviderMode` during runtime HTTP requests would break BYOK users. Meanwhile, `backend/src/env.ts` validates all env vars at startup (`serverEnvSchema`), yet Proposal 01 never registers `AI_RAG_MODE` or `AI_LIVE_EMBED` in `env.ts`. And in `wardrobe-agent/backend/app/config.py`, `Settings` has `llm_api_key` (generic OpenAI-compatible) but **no `dashscope_api_key`** field (and `extra="ignore"`), plus Section 1 references `APP_ENV=beta` for `todo-app` where `todo-app` uses `NODE_ENV`/`REPO_MODE`.
- **Required Architectural Revisions**:
  1. Keep `AI_KEY_REQUIRED` at `status: 402`. Validate `apiKey` (the resolved key passed to `hybridSearch` / `rerankWithFallback`) in runtime callers, and validate `process.env.DASHSCOPE_API_KEY` upfront in CLI scripts (`eval-rag.ts --live --send` or `AI_LIVE_EMBED=on` without BYOK).
  2. In `strictLive` mode (`--live --send` or `AI_LIVE_EMBED=on`), `AI_KEY_REQUIRED` must **fail fast** and bypass `firstSuccess` / `mixedCandidates` / `knowledge.ts` silent catches.
  3. Register `AI_RAG_MODE` and `AI_LIVE_EMBED` cleanly in `D:\todo-app\backend\src\env.ts` (`serverEnvSchema`), and add explicit `dashscope_api_key` / `rag_mode` fields to `wardrobe-agent/backend/app/config.py`. Keep `todo-app` (`NODE_ENV`/`AI_RAG_MODE`) and `wardrobe-agent` (`APP_ENV`) env contracts strictly separated.

---

### C6. Cross-Module Regression Risks: `rag-context.ts` Excerpt Query Drift & Holdout Leakage Risk in `_SEMANTIC_ALIASES`
- **Severity**: `MEDIUM`
- **Target**: `backend/src/ai/rag-context.ts`, `backend/tests/rag-context.test.ts`, `backend/scripts/eval-rag.ts`, `docs/evals/rag-holdout-queries.json`.
- **Concrete Failure Counterexamples**:
  1. **Query Rewrite Breaking `selectRelevantExcerpt` / `rag-context.test.ts`**: `formatKnowledgeContext(hits, q)` passes `q` to `selectRelevantExcerpt(hit.content, q)` (`rag-context.ts:104`). If `context.ts` or `knowledge.ts` passes `rewritten.canonicalQuery` (which stripped tokens or replaced words) instead of the original `rawQuery` (or `rawQuery + expandedTerms`), exact phrase matches in `selectRelevantExcerpt` (e.g., `"星河项目什么时候正式交付验收？"`) can miss the tail evidence window!
  2. **Holdout Overfitting & Unanswerable Gate Calibration**: `docs/evals/rag-holdout-queries.json` is specifically a holdout set to prevent overfitting. Adding query-specific aliases (e.g., `"加班吃饭"`→`"工作餐"`, `"凭据"`→`"密钥"`, `"加签"`→`"审批"`) directly into `_SEMANTIC_ALIASES` to hit `Recall@4 >= 0.90` in offline mode would constitute **holdout data leakage** and produce misleading offline metrics, while overly loose `MIN_LEXICAL_OVERLAP` thresholds will leak unanswerable queries (`"员工停车费报销标准是多少？"`).
- **Required Architectural Revisions**:
  1. Always pass `rawQuery` (optionally augmented, never narrowed) to `formatKnowledgeContext(hits, rawQuery)` so `rag-context.ts` preserves all original query n-grams.
  2. Enforce a **no-holdout-leakage rule** on `_SEMANTIC_ALIASES` (only general, pre-registered domain terms like `SunntoCoach`'s 2-entry dictionary, plus structural normalization) and require `eval-rag.ts --offline` to report `unanswerableWithHits == 0/2` explicitly as a pass gate alongside `Recall@4`.


---

## Round 2: Architect Rebuttal & Revised Design

All 6 Critic findings (`C1`–`C6`) are accepted and resolved in `proposals/01_rag_pipeline_proposal.md` (Round 2):

1. **C1 (`localDeterministicEmbed` & `pgvector` space mismatch)**: **Accepted**. Removed `localDeterministicEmbed` completely. In `offline_local` or degraded mode, `vecLiteral` is set to `null` so `pgvector` never compares hash vectors against `text-embedding-v4` `vector(1024)` columns. Offline/degraded retrieval uses collision-free sparse Char N-gram TF-IDF (`n=2..4`, `SunntoCoach/text_similarity.py` design) + BM25 (`scoreSparseTfidfBm25`). `quantizeRealVector` (`int8` / `binary`) is applied strictly to genuine DashScope `text-embedding-v4` vectors inside `BoundedQuantizedCache` (`MAX_QUANTIZED_CACHE_ENTRIES = 2048`).
2. **C2 (Mixed-turn intent gating)**: **Accepted**. Replaced single-label keyword skip with **Clause-Level Negative-Guard Gating**: leading greetings are stripped, and skipping is permitted ONLY when the remainder is `<= 24` chars, single-clause (no `顺便|另外|还有|[，,；;]`), has zero `?`/`？` and zero recall/interrogative/policy tokens, and matches a pure greeting or pure single-action CRUD pattern. Modes `'plan' | 'parse_text' | 'rank'` bypass skipping, and `search_knowledge`/`read_memory` tools remain active as a fallback.
3. **C3 (`wardrobe-agent` target & `candidate_meta` timing)**: **Accepted**. Removed `candidate_meta` from `route_query` and stopped text-RAG pruning of `WardrobeItem` (`< 80` items stay on deterministic SQL with `seasons_json`, `tags_json`, `care_note` included). Redirected `WardrobeRagPipeline` to `ConsultSession` + `ConsultMessage` + `SavingRecord`, long-tail `PitfallRule`s, and a new `backend/app/knowledge/*.md` domain KB.
4. **C4 (`NODE_ENV === 'test'` override)**: **Accepted**. Removed all `NODE_ENV === 'test'` implicit offline overrides from `resolveRagProviderMode()`. Mode is resolved strictly from CLI flags (`--offline`, `--live --send`), `AI_RAG_MODE`, `AI_LIVE_EMBED`, and resolved key presence, keeping `globalThis.fetch` mockable in `postgres-contract.test.ts` and `production-readiness.test.ts`.
5. **C5 (`402 AI_KEY_REQUIRED`, error propagation, `env.ts` & `config.py`)**: **Accepted**. Aligned `AI_KEY_REQUIRED` to `status: 402` (matching `user-key.ts`), added `strictLive` fail-fast rethrow bypassing `firstSuccess` / `mixedCandidates` / `knowledge.ts` / `rerankWithFallback` silent catches, registered all new flags in `D:\todo-app\backend\src\env.ts` (`serverEnvSchema`), and added `dashscope_api_key`, `rag_mode`, `rag_live_enabled`, `adaptive_context_enabled` to `wardrobe-agent/backend/app/config.py`.
6. **C6 (`rag-context.ts` query drift & holdout leakage)**: **Accepted**. Always pass original `rawQuery` to `formatKnowledgeContext(hits, rawQuery)` so `selectRelevantExcerpt` never loses original n-grams; banned holdout-derived terms from `_SEMANTIC_ALIASES`; added `unanswerableWithHits == 0` as an explicit gate in `eval-rag.ts --offline`.

---

## Round 2: Critic Re-Audit & Verdict

**Verdict**: **`CONVERGED`**

### Re-Audit Matrix (C1–C6)

| Refutation | Round 2 Resolution Verified | Codebase & Contract Check | Status |
|---|---|---|---|
| **C1** (`localDeterministicEmbed` & `pgvector` space corruption) | `localDeterministicEmbed` removed; `offline_local` / degraded sets `vecLiteral = null` and uses collision-free `scoreSparseTfidfBm25`; `quantizeRealVector` (`int8`/`binary`) restricted to genuine DashScope vectors inside `BoundedQuantizedCache` (`maxEntries = 2048`). | Matches `SunntoCoach/text_similarity.py` pattern; keeps `schema.sql` `vector(1024)` and `init-schema.ts` guards untouched; prevents orthogonal vector-space queries in `pgvector`. | **RESOLVED** |
| **C2** (Mixed-turn intent gating) | Clause-level negative-guard rules require `<= 24` chars after prefix strip, single clause, zero `?`/`？`, zero interrogative/recall/policy cues, and no policy-dependent entities; `'plan' | 'parse_text' | 'rank'` bypass skipping; `search_knowledge`/`read_memory` tools retained. | Tested against all 4 Round 1 counterexamples (`"早上好，帮我看看..."`, `"把买牛奶标为完成，顺便问下..."`, `"帮我建一个明天去上海出差订酒店的任务"`, `routes/ai.ts:/rank`). | **RESOLVED** |
| **C3** (`wardrobe-agent` target & `candidate_meta` timing) | Removed `candidate_meta` from `route_query`; stopped text-RAG pruning of `<80` `WardrobeItem` rows (left to SQL structured projection with `seasons_json`/`tags_json`/`care_note`); redirected RAG to `ConsultSession`+`ConsultMessage`+`SavingRecord`, long-tail `PitfallRule`, and `knowledge/*.md`. | Matches `schemas/consult.py` (`AnalyzeRequest` lacks `candidate_meta`) and preserves `consult_service.py:_sanitize_wardrobe_match` cross-category & clash detection. | **RESOLVED** |
| **C4** (`NODE_ENV === 'test'` override) | Removed `NODE_ENV === 'test'` offline override from `resolveRagProviderMode`; mode resolved solely from `{ live, send }`, `AI_RAG_MODE`, `AI_LIVE_EMBED`, and resolved `apiKey`. | Preserves `eval-rag.ts --live --send` (which sets `NODE_ENV = 'test'` at line 43) and keeps `globalThis.fetch` mockable in `postgres-contract.test.ts:294` & `production-readiness.test.ts:97`. | **RESOLVED** |
| **C5** (`402 AI_KEY_REQUIRED`, error propagation, `env.ts` & `config.py`) | `AI_KEY_REQUIRED` aligned to `status: 402`; `strictLive` bypasses `firstSuccess` / `mixedCandidates` / `knowledge.ts` / `rerankWithFallback` silent catches; new flags registered in `env.ts` (`serverEnvSchema`) and `wardrobe-agent/app/config.py` (`Settings`). | Matches `user-key.ts:24-27` (`status = 402`), `env.ts` Zod validation contract, and `config.py` (`APP_ENV=demo` defaults stay intact so `eval_suite.py` & `miniprogram.test.js` do not fail startup). | **RESOLVED** |
| **C6** (`rag-context.ts` query drift & holdout leakage) | Always passes original `rawQuery` to `formatKnowledgeContext(hits, rawQuery)`; holdout-derived terms banned from `_SEMANTIC_ALIASES`; `unanswerableWithHits == 0` added as explicit offline gate. | Preserves `rag-context.test.ts` contract (`selectRelevantExcerpt`, `[资料N]`) and protects integrity of `docs/evals/rag-holdout-queries.json`. | **RESOLVED** |

### Binding Implementation Invariants

1. **Key-Isolation Invariant (`??`, never `||`)**: In `resolveRagProviderMode`, `opts?.apiKey ?? process.env.DASHSCOPE_API_KEY` MUST use nullish coalescing (`??`), never logical OR (`||`), so a runtime BYOK caller passing `apiKey: ""` (user has no key and `AI_SHARED_KEY_FALLBACK !== 'on'`) never silently falls back to `process.env.DASHSCOPE_API_KEY`.
2. **Lazy Env Read Consistency (`env.ts` Principle 1)**: `rag-policy.ts` and `hybrid.ts` MUST read `process.env.AI_RAG_MODE` / `process.env.AI_LIVE_EMBED` lazily at call time (never caching `env.AI_RAG_MODE` at import time), matching `flags.ts` and `client.ts` so test overrides work without process restart, while `env.ts` performs startup format validation.
3. **`AI_HYBRID=off` Escape Hatch Preserved**: When `flagOff('AI_HYBRID')` is true, `hybridSearch` must preserve pure-vector-only semantics (`hybrid.ts:328`: if `embed` fails or mode is `offline_local`, return `[]` rather than silently falling back to `ILIKE`).
4. **Existing Public Signatures Preserved**: `hybridSearch(kind, deps, topK)`, `rrfMerge`, `orderCandidates`, `HYBRID_DIST_MAX = 0.6`, `rerank(apiKey, query, docs)`, `selectRelevantExcerpt`, `formatKnowledgeContext`, and `RAG_EXCERPT_MAX_CHARS = 300` remain backward-compatible for `hybrid.test.ts`, `rag-context.test.ts`, and `postgres-contract.test.ts`.
5. **No `schema.sql` / `init-schema.ts` Drift**: Zero changes to `kb_items.embedding` / `user_memories.embedding` (`vector(1024)`), table counts (17), index counts (14), or `ALTER TABLE plan_runs` count (4).

