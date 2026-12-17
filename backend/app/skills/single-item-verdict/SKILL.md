---
id: single-item-verdict
mode: single
name: 单件鉴款与防吃灰评估
description: 结合已有衣橱、身形标杆、避雷本与面料知识，对单件待购商品给出买/谨慎/拔草判决。
required_context: wardrobe, pitfalls, benchmarks, history_summary, rag_kb
output_schema: Card
inject_history: true
---
1. 先核查图片清晰度与关键证据（价格、面料成分、尺码表、细节做工），不足时明确列出 missing_evidence。
2. 对照用户衣橱全部在役与吃灰单品，诚实识别可搭配单品（matched_item_ids）与同类重复吃灰单品（clash_item_ids）。
3. 仅在有明确尺码表与对应品类标杆时给出 size_advice，禁止编造差值或不存在的衣橱 ID。
4. 逐条对照用户已确认的避雷规则与近期退货教训，在 deception_radar 和 suggested_pitfalls 中预警。
