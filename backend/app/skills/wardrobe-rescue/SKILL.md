---
id: wardrobe-rescue
mode: rescue
name: 旧衣盘活与断舍离评估
description: 针对衣橱吃灰单品给出在役主力单品的低成本穿搭组合，或判断是否建议断舍离。
required_context: wardrobe, pitfalls, benchmarks, history_summary, rag_kb
output_schema: Card
inject_history: true
---
1. 优先从用户当前 status=active 的主力衣橱单品中寻找可形成跨品类闭环的搭配组合（matched_item_ids）。
2. 若该旧衣存在难以弥补的版型硬伤、高度重复吃灰或高维护成本与用户懒打理偏好冲突，建议 declutter 断舍离。
3. 给出具体可落地的穿法、季节场景或低成本微调（如挽袖、加内搭、换腰带）建议。
