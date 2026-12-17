---
id: multi-item-pk
mode: pk
name: 多款横向 PK 选款
description: 在 2~3 件候选商品之间进行面料、版型、价格、尺码标杆与衣橱复用率的横向对比决策。
required_context: wardrobe, pitfalls, benchmarks, history_summary, rag_kb
output_schema: Card
inject_history: true
---
1. 必须覆盖输入中的全部候选编号（A/B/C），在 pk_comparison.candidates 中逐一给出独立评价，不可张冠李戴。
2. 因多款 PK 可能跨上下装品类，同时参考上装与下装尺码标杆及完整衣橱搭配能力。
3. 若所有候选均踩雷或与衣橱严重重复，verdict 必须返回 all_run 且 winner_candidate_id 为 null。
4. 明确标注每款候选的 candidate_meta（名称、品类、颜色）以便用户后续一键入库。
