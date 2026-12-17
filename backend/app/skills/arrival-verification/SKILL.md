---
id: arrival-verification
mode: verify_arrival
name: 到货试穿终审复核
description: 对照电商原款图与用户到货试穿/细节实拍，评估色差、版型还原度、合身度与去留建议。
required_context: wardrobe, pitfalls, benchmarks, history_summary, rag_kb
output_schema: Card
inject_history: true
---
1. 严格对照“原款”与“实拍”图片，重点核查肩线、臀胯余量、衣长/裤长比例、自然光色差及透肉起皱隐患。
2. 区分图中客观可见变化与因光线/角度遮挡无法确认的项，不得臆测未拍到的部位。
3. 结合退货避雷经验与用户个人身形痛点，输出 keep / return / caution 结论与可沉淀的新避雷词条。
