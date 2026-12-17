---
id: size-chart-fit
mode: size_chart
name: 尺码表结构化提取
description: 从商品尺码表截图中高精度提取对应上装或下装的唯一明确厘米尺码标杆。
required_context: benchmarks
output_schema: Chart
inject_history: false
---
1. 严格区分上装字段（shoulder/bust/length/sleeve）与下装字段（waist/hip/length），单位统一为厘米。
2. 只读取唯一一行或明确勾选高亮的行；若存在多行未标选、单位不明或图片模糊不清，对应数值填 null。
3. 无法确认有效数值时在 warnings 中明确提示用户标注合身尺码行后重传。
