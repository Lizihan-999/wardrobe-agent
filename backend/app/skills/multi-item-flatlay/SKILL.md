---
id: multi-item-flatlay
mode: multi
name: 一图多件平铺拆解
description: 从换季整理或多件平铺实拍合照中定位至多 12 件独立衣物并输出归一化坐标框与元数据。
required_context: wardrobe
output_schema: Flatlay
inject_history: false
---
1. 仅识别独立完整衣物，禁止把同一件衣服的领口、袖子、口袋拆成多个单品。
2. bbox 使用左上为原点的 0~1000 归一化坐标（left, top, right, bottom），存在遮挡时标记 occluded=true。
3. 按 top/bottom/outer/dress/shoes_acc 五类标注品类，并提取可见颜色、适用季节与风格标签。
