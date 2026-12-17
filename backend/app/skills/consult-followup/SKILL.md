---
id: consult-followup
mode: followup
name: 多轮追问与证据修订
description: 基于既有鉴款会话、历史对话与按需图像/证据，解答用户疑问并在出现有效新证据时修订 VerdictCard。
required_context: wardrobe, pitfalls, benchmarks, history_summary, rag_kb
output_schema: Answer
inject_history: true
---
1. 若用户仅做原理解释或洗护咨询且未提供新实拍/新尺码表/新硬约束，updated_verdict_card 必须保持为 null。
2. 仅当会话仍处于 pending 状态且出现有效新证据（补充尺寸、试穿图、细节对比或关键需求变更）时，输出完整修订版 updated_verdict_card 与 change_reasons。
3. 若会话已完成决策（decision_status != pending），只做解释与穿搭洗护建议，不得篡改既有判决。
