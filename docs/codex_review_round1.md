# 「买前拔草 & 防吃灰买手 Agent」架构与产品评审（Round 1）

已完整阅读 [MASTER_PLAN.md](C:/Users/lzh/.gemini/antigravity/scratch/wardrobe-agent/MASTER_PLAN.md) 和 [docs/prompt_for_codex_r1.md](C:/Users/lzh/.gemini/antigravity/scratch/wardrobe-agent/docs/prompt_for_codex_r1.md)。

**总体结论：产品方向值得做，技术栈选型合理，但当前 v1.0 还不适合直接交给 Claude Opus 全量编码。**

最需要解决的是业务数据的一致性。现有方案对页面和功能描述得很详细，但多个页面可以通过不同接口修改同一份业务数据，缺少明确的状态转换约束。即使生成的代码能够运行，用户连续使用几天后，也可能出现重复记账、错误退货、衣橱状态冲突、AI 引用不存在的衣服等问题。

建议先将以下问题补入 `MASTER_PLAN v1.1`。

| 优先级 | 当前漏洞 | 可能造成的结果 |
|---|---|---|
| P0 | PK 多款商品共用一个决策状态 | 无法表达买了 A 和 B，后来只退了 B |
| P0 | 拔草、入库存在多个写入入口 | 重复入库、重复记账 |
| P0 | 到货终审没有明确关联原始购买记录 | 退错商品、终审后仍可重复决定 |
| P0 | 决定退货立即计入省钱金额 | 账本虚高，退款失败无法处理 |
| P0 | BBox 坐标格式依赖模型遵守 Prompt | 裁错衣服且程序不报错 |
| P0 | 追问同时存在 `verdict_patch` 和 `updated_verdict_card` | 前后端更新逻辑不一致 |
| P0 | 单用户默认 `id=1`，图片公开访问 | 一旦多人体验，档案和试穿照可能互相可见 |
| P1 | 衣橱为空仍可能触发孤品警告 | 新用户首次体验就得到误导性结论 |
| P1 | 模型超时、切后台、跨 Tab 缺少恢复机制 | 用户重复提交或丢失诊断结果 |
| P1 | Mock 与真实识别缺少数据边界 | 演示数据污染真实衣橱和账本 |

以下按四个议题展开。

---

# 一、业务闭环与状态机一致性

## 1.1 当前最大的架构问题：会话状态承担了太多职责

原方案第 143 行定义了：

```python
decision_status = (
    "pending" | "bacao" | "bought_pending" |
    "bought_active" | "returned" |
    "kept" | "decluttered"
)
```

考虑一个实际案例。

用户对三件衣服进行 PK：

- A，白色衬衫，199 元。
- B，针织开衫，259 元。
- C，牛仔外套，399 元。

用户买了 A 和 B，A 到货后留下，B 退货，C 没买。

请问原始 `ConsultSession.decision_status` 最终是什么？

`kept`、`returned`、`bought_active` 都无法完整表达这个事实。

**建议将会话决策、实物生命周期、账本记录拆成三个独立维度。**

| 对象 | 负责记录 | 唯一事实来源 |
|---|---|---|
| `ConsultSession` | 用户对这次咨询最终做了什么决定 | 会话表 |
| `WardrobeItem` | 这件实际持有的衣服现在处于什么状态 | 衣橱表 |
| `SavingRecord` | 哪一次行为产生了多少已确认的节省金额 | 账本表 |
| `PitfallRule` | 用户确认以后需要遵守的个人偏好 | 避雷本表 |

模型给出的 `verdict` 单独保存。AI 可以建议退货，最终决定必须由用户确认。

---

## 1.2 建议重新定义状态枚举

### A. 会话决策状态

```python
decision_status = Literal[
    "pending",
    "bacao",
    "bought",
    "kept",
    "return_requested",
    "rescued",
    "decluttered",
    "dismissed"
]
```

不同模式允许的决策必须严格限制。

| 会话模式 | 允许的最终决策 |
|---|---|
| `single` | `bacao`、`bought`、`dismissed` |
| `pk` | `bacao`、`bought`、`dismissed` |
| `verify_arrival` | `kept`、`return_requested`、`dismissed` |
| `rescue` | `rescued`、`decluttered`、`dismissed` |

原始购买会话在用户确认购买后固定为 `bought`。

后续到货、退货、吃灰等变化，通过关联的衣橱单品查询。无需不断改写原始购买历史。

### B. 衣橱单品状态

建议在现有三个状态基础上增加三个状态。

```python
status = Literal[
    "pending_verify",
    "active",
    "idle",
    "return_pending",
    "returned",
    "archived"
]
```

完整生命周期如下。

```text
                 买前鉴款 / PK
                      │
             ┌────────┴────────┐
             │                 │
           拔草               入手
             │                 │
          省钱账本       ┌──────┴──────┐
          个人避雷本      │             │
                      线下已买       网购下单
                         │             │
                         │       pending_verify
                         │             │
                         │         到货终审
                         │        ┌────┴────┐
                         │       留下       退货
                         │        │          │
                         ▼        ▼    return_pending
                           active            │
                             ↕          确认退款到账
                            idle             │
                             │           returned
                          旧衣盘活            │
                         ┌───┴───┐       止损账本
                       继续穿   断舍离     个人避雷本
                         │        │
                       active  archived
```

额外允许 `return_pending → pending_verify`，用于用户撤销退货。

`returned` 和 `archived` 不参与日常衣橱计数、搭配推荐、撞款检查，但保留历史关联。

---

## 1.3 四张表应该如何联动

建议直接把以下矩阵写入新版总方案。

| 用户操作 | consult_sessions | wardrobe_items | saving_records | pitfall_rules |
|---|---|---|---|---|
| 完成鉴款 | `pending` | 不变 | 不变 | 不变 |
| 确认拔草 | `bacao` | 不创建 | 新增一条 | 写入确认的规则 |
| 网购入手 | `bought` | 新增 `pending_verify` | 不变 | 不变 |
| 直接入库 | `bought` | 新增 `active` | 不变 | 不变 |
| 发起终审 | 创建新终审会话 | 不变 | 不变 | 不变 |
| 终审留下 | 终审会话 `kept` | 原单品转 `active` | 不变 | 不变 |
| 确认申请退货 | 终审会话 `return_requested` | 转 `return_pending` | 不记金额 | 暂不写入 |
| 确认退款到账 | 保留终审历史 | 转 `returned` | 新增退货记录 | 写入确认的规则 |
| 生成盘活方案 | 创建盘活会话 | 不变 | 不变 | 不变 |
| 确认重新穿着 | `rescued` | `idle → active` | 不变 | 不变 |
| 确认断舍离 | `decluttered` | `idle → archived` | 不变 | 不变 |

**特别注意，AI 生成了一套搭配方案，并不代表用户已经成功盘活了这件衣服。**

建议将现在的 `rescue_ok` 展示文案改成「找到可行搭配」，结果页增加：

- `👗 我准备这样穿`
- `✅ 已经穿过，转为主力`
- `🕸️ 暂时保持闲置`
- `📦 确认断舍离`

只有用户确认实际重新穿着，才改变衣橱状态。

---

## 1.4 必须新增的数据库字段

保留当前 SQLite 技术方案即可，无需引入 Redis、消息队列或复杂的工作流框架。

### consult_sessions

| 新增字段 | 类型 | 用途 |
|---|---|---|
| `user_id` | Integer | 用户归属 |
| `version` | Integer，默认 1 | 防止旧页面覆盖新状态 |
| `parent_session_id` | Integer，nullable | 关联原始购买咨询 |
| `target_item_id` | Integer，nullable | 终审、盘活对应的衣橱单品 |
| `target_item_version` | Integer，nullable | 发起咨询时单品的版本 |
| `verdict_revision` | Integer | 诊断卡修订次数 |
| `decision_payload_json` | Text，nullable | 保存选中了哪些商品及确认信息 |
| `decided_at` | DateTime，nullable | 最终决策时间 |
| `updated_at` | DateTime | 最近更新时间 |

### wardrobe_items

| 新增或修改字段 | 类型 | 用途 |
|---|---|---|
| `user_id` | Integer | 用户归属 |
| `candidate_id` | String，nullable | PK 对应的 A/B/C |
| `version` | Integer | 并发控制 |
| `paid_price_fen` | Integer，nullable | 实际支付金额，单位分 |
| `received_at` | DateTime，nullable | 实际签收时间 |
| `return_deadline` | DateTime，nullable | 用户确认的退货截止时间 |
| `updated_at` | DateTime | 状态更新时间 |

### saving_records

新增：

```text
user_id
wardrobe_item_id       nullable
source                 manual | decision
amount_fen             integer nullable
voided_at              datetime nullable
```

金额全部使用整数分，避免 `Float` 累计误差。

`null` 表示金额未知，`0` 表示确认金额为零。两者可以都计算件数，但不能混为一种业务含义。

### pitfall_rules

新增：

```text
user_id
rule_key
source_session_id
deleted_at
```

`rule_key` 用于规则去重，可以先采用 Unicode 规范化、去除首尾空格、合并连续空白后的文本。

首版不需要引入向量语义去重。

有一个容易遗漏的细节：用户手动关闭了一条避雷规则后，下次拔草再次识别到这条规则，不能自动重新启用。

---

## 1.5 幂等性必须由数据库兜底

原方案第 171 行允许通过 `/profile/savings` 写入拔草记录，第 182 行又允许通过 `/decision` 写入。

这是明显的双写入口。

建议统一职责。

| 接口 | 职责 |
|---|---|
| `POST /api/consult/{id}/decision` | 所有咨询相关的业务决策 |
| `POST /api/profile/savings` | 仅手工新增账本记录 |
| `POST /api/wardrobe` | 仅用户主动录入已有衣物 |
| `POST /api/wardrobe/{id}/confirm-refund` | 确认退款到账 |
| `POST /api/wardrobe/{id}/cancel-return` | 撤销退货操作 |

买前咨询产生的入库操作只能从 `decision` 进入。

### 第一层：前端防重复点击

```javascript
if (this.data.submitting) return

this.setData({ submitting: true })

try {
  await submitDecision()
} finally {
  this.setData({ submitting: false })
}
```

这一层改善交互体验，无法单独保证数据一致性。

### 第二层：请求幂等键

每次用户确认操作时生成一个 `Idempotency-Key`。

```http
POST /api/consult/12/decision
Idempotency-Key: 94d29c35-7458-4e61-8012-507b620781f6
```

后端保存幂等记录，至少包含：

```text
user_id
idempotency_key
request_hash
response_json
created_at
```

处理规则：

- 相同 Key、相同请求内容，返回第一次提交的结果。
- 相同 Key、不同请求内容，返回 `409 IDEMPOTENCY_CONFLICT`。
- 不同 Key、同一会话已被决策，返回 `409 ALREADY_DECIDED`。
- 网络超时后的重试必须复用原来的 Key。

### 第三层：数据库唯一约束

```sql
CREATE UNIQUE INDEX uq_session_candidate
ON wardrobe_items(user_id, source_session_id, candidate_id)
WHERE source_session_id IS NOT NULL;

CREATE UNIQUE INDEX uq_bacao_session
ON saving_records(user_id, session_id)
WHERE record_type = 'bacao'
  AND session_id IS NOT NULL;

CREATE UNIQUE INDEX uq_return_item
ON saving_records(user_id, wardrobe_item_id)
WHERE record_type = 'return'
  AND wardrobe_item_id IS NOT NULL;

CREATE UNIQUE INDEX uq_user_rule
ON pitfall_rules(user_id, rule_key);
```

来自咨询的单品必须具有非空 `candidate_id`，单件鉴款固定使用 `A`，避免 SQLite 的 NULL 唯一性行为绕过去重。

SQLite 支持这种部分唯一索引，能够同时保留手工录入和自动业务记录。[SQLite 官方索引文档](https://sqlite.org/partialindex.html)

### 第四层：单事务状态转换

建议把所有业务决策集中在 `decision_service.py`。

```python
BEGIN IMMEDIATE

检查幂等记录
检查会话归属和模式
检查 expected_version

原子更新会话状态
确认 affected_rows == 1

更新或创建衣橱单品
写入省钱账本
写入已确认的避雷规则
保存幂等响应

COMMIT
```

其中关键操作是条件更新。

```sql
UPDATE consult_sessions
SET decision_status = 'bacao',
    version = version + 1
WHERE id = :session_id
  AND user_id = :user_id
  AND decision_status = 'pending'
  AND version = :expected_version;
```

影响行数为零，整笔事务回滚。

终审还需要对目标单品执行同样的条件更新，避免两个终审会话分别选择留下和退货。

SQLite 的 `BEGIN IMMEDIATE` 会尝试提前获得写事务，必须处理 `SQLITE_BUSY`，并在每条数据库连接上启用外键约束。[SQLite 事务文档](https://www.sqlite.org/lang_transaction.html) · [外键文档](https://www.sqlite.org/foreignkeys.html)

**严禁把 8～25 秒的 VLM 推理放在数据库写事务中。** 商品属性提前提取，用户确认后只进行短事务写入。

### 实际验证结果

我使用本机 SQLite 3.50.4 做了独立的内存数据库原型测试。

| 测试 | 实际结果 |
|---|---|
| 20 个连接使用相同 Key 并发拔草 | 1 次写入，19 次重放 |
| 20 个连接使用不同 Key 并发入库 | 1 次写入，19 次冲突 |
| 20 个连接交替执行拔草和入库 | 1 次写入，19 次冲突 |
| 写完账本后主动制造异常 | 会话、账本、规则全部回滚 |
| 两个终审会话先退货再尝试留下 | 第二次操作被拒绝 |
| 已关闭规则再次被命中 | 保持关闭 |
| 退货记录作废后再次自动记账 | 唯一约束拦截 |

该验证说明上述核心设计可行。它还没有覆盖实际 FastAPI、SQLAlchemy 连接池和磁盘数据库的集成行为。

---

## 1.6 省钱账本存在一个产品逻辑陷阱

三件衣服 PK，价格分别为 199、259、399 元，Agent 建议全员拔草。

用户究竟省了多少钱？

直接相加得到 857 元，但用户原本可能只计划买一件。

如果按 857 元记账，产品使用越久，用户越容易失去对账本的信任。

建议确定以下口径。

| 场景 | 记账规则 |
|---|---|
| 单件拔草 | 默认填入识别价格，用户确认 |
| PK 全员拔草 | 用户选择原本最想买的一款，或手动输入预计支出 |
| PK 买了 A、放弃 B/C | 默认不自动计算 B/C 的节省金额 |
| 到货退货 | 按实际确认的退款金额记录 |
| 价格未知 | 只记件数，不累加金额 |

看板建议拆成两项：

> 累计避免支出 ¥1,298  
> 已确认退货退款 ¥459

这两个指标含义清晰，也便于用户理解。

删除账本记录时采取逻辑作废，不自动撤销购买历史或重新改变衣橱状态。是否删除关联避雷规则由用户单独决定。

---

## 1.7 「7 天无理由」目前缺少真正的时间闭环

现在方案提了很多次 7 天，但数据库里没有签收时间。

因此系统无法判断还剩几天，也无法判断退货窗口是否已经结束。

建议为 `pending_verify` 单品增加：

- `📦 已签收，开始试穿核验`
- `⏰ 设置退货截止日期`
- `🔙 已申请退货`
- `💰 已收到退款`

按中国现行《网络购买商品七日无理由退货暂行办法》，相关七日期间从消费者签收商品的次日起算，同时存在商品适用范围、商品完好等条件。[市场监管总局原文](https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/fgs/art/2023/art_26ca8fe29e184edd899fa0a7a060d935.html)

因此界面应展示「预计剩余 2 天，请核对订单售后期限」，允许用户按实际订单修改日期，不能承诺所有商品均支持七天退货。

---

# 二、多模态 VLM 兼容性与 BBox 裁切鲁棒性

## 2.1 必须先承认一个客观限制

**仅凭四个坐标数字，无法可靠判断它们属于哪一种坐标系。**

截至 2026 年 12 月 15 日，我核对了相关模型的一手文档。

| 模型 | 官方文档中的坐标特点 |
|---|---|
| Gemini | 示例使用 `[ymin,xmin,ymax,xmax]`，归一化至 0～1000 |
| Qwen2.5-VL | 使用缩放后图像的绝对像素坐标 |
| Qwen3-VL 等后续系列 | 官方说明采用 0～999 相对坐标 |
| GPT 视觉模型 | 官方明确提示精确空间定位存在能力限制 |
| 豆包视觉 | 需要根据实际接入的具体模型版本验证，不能预设统一规则 |

参考：[Gemini 图像理解文档](https://ai.google.dev/gemini-api/docs/image-understanding) · [阿里云视觉理解文档](https://www.alibabacloud.com/help/en/model-studio/vision) · [OpenAI 视觉能力限制](https://platform.openai.com/docs/guides/images-vision)

这意味着即使这些模型都可以使用 `AsyncOpenAI` 调用，坐标语义仍然需要适配。

### 一个实际反例

假设图片尺寸为 1200 × 800，模型返回：

```json
[100, 200, 400, 600]
```

我使用本机 Pillow 12.0.0 做了裁切验证。

| 解释方式 | 转换后的 Pillow 坐标 | 实际裁切尺寸 |
|---|---|---|
| XYXY，0～1000 | `(120,160,480,480)` | 360 × 320 |
| YXYX，0～1000 | `(240,80,720,320)` | 480 × 240 |
| XYXY，像素坐标 | `(100,200,400,600)` | 300 × 400 |

三种解释全部合法，全部可以正常生成图片，内容却完全不同。

所以以下逻辑一定不能直接用于生产：

```python
if max(bbox) <= 1:
    ...
elif max(bbox) <= 1000:
    ...
else:
    ...
```

它会产生最难发现的一类错误——程序执行成功，业务结果错误。

---

## 2.2 推荐将 BBox 改成具名字段

现在方案使用四元素数组。建议对模型统一要求如下结构。

```json
{
  "coord_space": "norm1000",
  "items": [
    {
      "name": "米白色圆领针织衫",
      "category": "top",
      "color": "米白",
      "bbox": {
        "left": 80,
        "top": 120,
        "right": 460,
        "bottom": 710
      },
      "occluded": false
    }
  ]
}
```

具名字段可以明显减少 XY 顺序交换的问题。

### 建议直接写入系统 Prompt 的约束

```text
你是一名服装目标检测助手。

请识别图片中可以独立录入衣橱的服装和配饰。

坐标规则：
1. 图片左上角为原点。
2. X 轴向右增加，Y 轴向下增加。
3. 图片宽度和高度分别归一化到 0～1000。
4. bbox 必须使用具名对象，禁止使用数组。
5. left、right 表示水平方向。
6. top、bottom 表示垂直方向。
7. 必须满足：
   0 <= left < right <= 1000
   0 <= top < bottom <= 1000
8. 整张图片对应：
   {"left":0,"top":0,"right":1000,"bottom":1000}
9. 图片右上四分之一区域对应：
   {"left":500,"top":0,"right":1000,"bottom":500}

识别规则：
- 每件实际存在的服装只输出一次。
- 不识别衣架、背景、桌布和印刷图案。
- 不把袖子、领口、裤腿拆成独立服装。
- 存在严重遮挡时将 occluded 标记为 true。
- 无法可靠定位时省略该单品。
- 没有可识别衣物时返回空数组。
- 不得编造画面中不存在的衣服。
- 仅返回合法 JSON。
```

即使使用这一套 Prompt，后端仍然需要校验。

---

## 2.3 后端推荐的坐标归一化算法

在 `llm_agent.py` 和 Pillow 裁切逻辑之间增加一个很薄的坐标转换层。

```text
模型原始结果
    ↓
模型坐标格式适配
    ↓
统一转换为 XYXY，0～1
    ↓
范围、面积、重复框校验
    ↓
转换为实际像素
    ↓
Pillow 裁切
    ↓
用户预览确认
```

### 第一原则：识别图和裁切图使用同一坐标基准

```python
from PIL import Image, ImageOps

image = ImageOps.exif_transpose(Image.open(file))
image = image.convert("RGB")
image.thumbnail((1600, 1600))

width, height = image.size
```

完成旋转校正和缩放后，保存这一版本，再将同一版本编码发送给模型。

不能将旋转前的尺寸、旋转后的图片和模型返回的坐标混用。

[Pillow EXIF 修正说明](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html) · [Pillow crop 参数定义](https://pillow.readthedocs.io/en/stable/reference/Image.html)

### 第二原则：显式区分坐标格式

下面是一份可以作为实现依据的核心算法。

```python
import math

def normalize_bbox(
    raw, order, space, image_size, model_size=None
):
    if len(raw) != 4:
        raise ValueError("INVALID_BBOX")

    if not all(
        type(v) in (int, float) and math.isfinite(v)
        for v in raw
    ):
        raise ValueError("INVALID_COORDINATE")

    if order == "xyxy":
        left, top, right, bottom = raw
    elif order == "yxyx":
        top, left, bottom, right = raw
    else:
        raise ValueError("UNKNOWN_ORDER")

    if space == "px":
        if not model_size:
            raise ValueError("UNKNOWN_PIXEL_FRAME")
        sx, sy = model_size
    elif space in ("norm1", "norm999", "norm1000"):
        sx = sy = {
            "norm1": 1,
            "norm999": 999,
            "norm1000": 1000
        }[space]
    else:
        raise ValueError("UNKNOWN_SPACE")

    if sx <= 0 or sy <= 0:
        raise ValueError("INVALID_FRAME")

    left, right = left / sx, right / sx
    top, bottom = top / sy, bottom / sy

    if not (
        -0.005 <= left < right <= 1.005
        and -0.005 <= top < bottom <= 1.005
    ):
        raise ValueError("OUT_OF_RANGE")

    left, top = max(0, left), max(0, top)
    right, bottom = min(1, right), min(1, bottom)

    w, h = image_size

    if (right - left) * w < 16 or (bottom - top) * h < 16:
        raise ValueError("BOX_TOO_SMALL")

    return (
        math.floor(left * w),
        math.floor(top * h),
        math.ceil(right * w),
        math.ceil(bottom * h)
    )
```

需要特别注意，`px` 使用的是模型实际采用的坐标参考尺寸。如果模型经过内部缩放或补边，必须获得对应的变换关系。无法确认时不能假设它等于原图尺寸。

### 第三原则：制定异常处理矩阵

| 异常 | 建议处理 |
|---|---|
| 坐标轻微越界 | 容忍 0.5%，裁回合法范围 |
| 明显越界 | 拒绝该框 |
| `left >= right` | 拒绝，不自动交换 |
| 非数字、NaN、Infinity | 拒绝 |
| 宽高小于 16px | 标为不可用 |
| 面积特别小 | 提示用户检查 |
| 同类别框 IoU 超过 0.85 | 标记疑似重复，允许用户选择 |
| 多种坐标解释均合法 | 禁止静默猜测，重新请求或手动确认 |
| 所有框无效 | 返回原图和重新拆分入口 |

0.5%、16px、0.85 是建议的首版工程阈值，需要结合真实衣服照片校准。

---

## 2.4 一图多件真正需要补的是裁切预览体验

现有方案第 66 行只允许用户修改名称、状态和勾选入库。

如果 AI 把两件衣服框到了一起，用户没有补救路径。

建议批量录入流程调整为：

```text
上传平铺图
    ↓
识别出 5 件衣服
    ↓
原图显示编号框 ①②③④⑤
    ↓
下方展示五张裁切缩略图
    ↓
点击某一张
    ↓
调整裁切范围 / 删除 / 修改名称
    ↓
确认入库 4 件
```

后端响应建议包含：

```json
{
  "analysis_id": "an_82d1",
  "source_image_id": "img_001",
  "source_width": 1200,
  "source_height": 800,
  "items": [
    {
      "draft_id": "draft_01",
      "name": "米色针织衫",
      "category": "top",
      "bbox_norm": [0.08, 0.12, 0.46, 0.71],
      "crop_image_url": "/uploads/crops/01.jpg",
      "needs_review": false,
      "warnings": []
    }
  ]
}
```

统一规定前端接收的 `bbox_norm` 永远为 XYXY、0～1。

模型差异全部由后端消化。

分析接口只生成草稿，确认批量入库后才创建正式 `wardrobe_items`。同一个 `draft_id` 只能确认一次，未确认的裁切图定期清理。

---

## 2.5 多轮追问应该什么时候刷新诊断卡

原方案第 53 行使用 `verdict_patch`，第 181 行使用 `updated_verdict_card`。

**建议删除 `verdict_patch`，统一采用完整诊断卡替换。**

目前诊断卡的数据量很小，维护局部 JSON Patch 的复杂度明显高于节省的传输成本。

### 定义明确的更新决策

| 用户追问 | 是否更新诊断卡 | 原因 |
|---|---|---|
| 为什么你觉得它显壮？ | 否 | 解释已有结论 |
| 有没有其他穿搭方法？ | 通常否 | 补充建议 |
| 那我应该买 M 还是 L？ | 视新增证据而定 | 可能改变尺码建议 |
| 我补了一张尺码表 | 需要重新评估 | 新增有效证据 |
| 原价 399，现在只要 159 | 需要重新评估 | 性价比发生变化 |
| 我其实只能接受 200 元以内 | 需要重新评估 | 预算约束变化 |
| 刚才说错了，面料是纯羊毛 | 需要重新评估 | 原始事实被纠正 |
| 哈哈哈你说得好毒 | 否 | 普通对话 |
| 已经决定买了，怎么洗？ | 否 | 已决策会话仅补充咨询 |

重新评估后，如果核心结论、风险、尺码建议、价格判断、PK 排名或衣橱匹配发生实质变化，再刷新顶部卡片。

### 推荐唯一的追问接口契约

只回复文本：

```json
{
  "session_id": 12,
  "version": 5,
  "reply": "这件显壮主要是因为肩线外扩。",
  "updated_verdict_card": null,
  "verdict_revision": 1,
  "change_reasons": []
}
```

需要更新卡片时：

```json
{
  "session_id": 12,
  "version": 6,
  "reply": "补充尺码表后，我建议放弃这件。",
  "updated_verdict_card": {
    "mode": "single",
    "verdict": "run",
    "one_liner": "肩宽比你的合身标杆大了6厘米",
    "dust_prob": 85,
    "detected_price_fen": 19900,
    "deception_radar": [],
    "wardrobe_match": {
      "status": "unknown",
      "matched_items": [],
      "clash_items": [],
      "styling_tips": []
    },
    "suggested_pitfalls": [
      "避免肩线过度外扩的上衣"
    ],
    "pk_comparison": null
  },
  "verdict_revision": 2,
  "change_reasons": ["size_chart_added"]
}
```

前端只需要：

```javascript
if (res.updated_verdict_card) {
  this.setData({
    verdictCard: res.updated_verdict_card
  })
}
```

建议额外展示一个变化提示。

> 已根据新尺码表修正建议  
> 🟡 谨慎入手 → 🔴 建议拔草

这能让用户明确感受到补充信息产生的价值。

### 多轮上下文还需要防止两个问题

1. 保存原始输入和修正后的有效事实，后续以用户最近确认的值为准，避免模型继续引用旧预算。
2. 追问请求携带 `expected_version`。旧请求晚返回时不能覆盖新诊断卡。

会话已完成决策后仍可追问，但锁定决策状态和历史诊断卡，避免历史账本与后续 AI 结论互相矛盾。

---

# 三、微信小程序真机与模拟器工程规范

## 3.1 超时与长推理

微信官方 API 类型定义中，`wx.request` 的默认超时是 60000ms，`wx.uploadFile` 的响应 `data` 类型为字符串，`wx.switchTab` 的路径后不能携带参数。[微信小程序官方 API 类型定义](https://github.com/wechat-miniprogram/api-typings/blob/master/types/wx/lib.wx.api.d.ts)

因此，8～25 秒的推理通常可以在默认请求时间内完成，但上传耗时、模型重试、服务端排队和切后台都会增加失败概率。

建议首版明确设定超时预算。

| 环节 | 建议初始值 |
|---|---:|
| 单图上传超时 | 30 秒 |
| 常规读写接口 | 10 秒 |
| 单次模型请求 | 35 秒 |
| 同步分析接口总预算 | 50 秒 |
| 小程序分析请求 | 60 秒 |

服务端显式设置 SDK 的重试策略。OpenAI Python SDK 支持通过 `max_retries` 控制自动重试。[官方 SDK 文档](https://github.com/openai/openai-python)

```python
client = AsyncOpenAI(
    api_key=settings.llm_api_key,
    base_url=settings.llm_base_url,
    timeout=35,
    max_retries=0
)
```

业务层再决定是否在剩余时间内重试。

不要让 SDK、FastAPI 服务层、小程序请求封装同时自动重试，否则一次用户操作可能触发多次付费推理。

### 建议的长期方案

如果真实模型测试中频繁超过同步预算，升级为异步任务。

```http
POST /api/consult/analyze
```

```json
{
  "analysis_id": "an_123",
  "status": "processing"
}
```

```http
GET /api/analyses/an_123
```

状态统一为：

```text
queued → processing → succeeded
                    → failed
```

首版可以继续使用 SQLite 保存任务状态，无需直接上 Celery。

即便先采用同步请求，也必须保存客户端生成的 `request_id`，并提供按请求 ID 查询结果的能力，用户切后台回来后能够找回已完成的分析。

---

## 3.2 Loading 不能只用一个转圈

等待 20 秒对于穿搭咨询已经很长，尤其在逛街场景中。

建议设计独立的分析中组件。

| 时间 | 用户看到的反馈 |
|---|---|
| 上传阶段 | 正在上传图片，2/4 |
| 推理开始 | 已收到图片，正在分析 |
| 8 秒后 | 正在综合你的档案和衣橱信息 |
| 15 秒后 | 本次图片较多，可以先去看看衣橱 |
| 超过预算 | 分析暂未完成，提供查询结果或重试 |

后端没有真实阶段事件时，不要伪造精确百分比或宣称某项检查已经完成。

允许用户离开页面。再次进入时恢复上次请求状态。

---

## 3.3 图片 URL 必须建立唯一规范

原方案同时返回：

```json
{
  "url": "/uploads/xxx.jpg",
  "full_url": "http://127.0.0.1:8000/uploads/xxx.jpg"
}
```

这很容易导致本机开发正常，换到真机后全部图片失效。

建议：

- 数据库保存图片 ID 和相对路径。
- API 统一返回 `image_id`、`image_url`。
- 前端统一处理展示地址。
- 模型调用由后端读取校验过的本地图片。
- 业务请求优先传递 `image_id`。

```javascript
const BASE_URL = 'https://api.example.com'

function resolveImageUrl(path) {
  if (!path) return '/assets/placeholder.png'

  if (/^https:\/\//i.test(path)) return path

  if (/^(wxfile:|file:|data:|http:\/\/tmp\/)/i.test(path)) {
    return path
  }

  return BASE_URL.replace(/\/+$/, '') +
    '/' + path.replace(/^\/+/, '')
}
```

建议在统一的数据转换函数里生成 `display_image_url`，不要让各个 WXML 页面自行拼接地址。

### 真机环境必须注意

| 环境 | 后端连接方式 |
|---|---|
| 开发者工具 | 本机调试地址 |
| 手机局域网调试 | 可访问的开发机地址及对应调试配置 |
| 正式体验版 | 已配置的 HTTPS 合法域名 |
| 正式发布 | HTTPS、有效证书、正确的服务器域名配置 |

手机访问 `127.0.0.1` 指向手机自身。

调试时关闭域名校验能够访问，并不能证明正式环境可以正常运行。微信网络规则还涉及后台请求中断、域名与证书校验等行为。[微信网络规范参考](https://wdk-docs.github.io/wxadev-docs/framework/ability/network.html)

---

## 3.4 图片上传不能直接无限制 Promise.all

PK 最多三款，每款三张，总共九张。

如果每张原图 6MB，一次可能上传 54MB。

建议明确以下规范。

| 项目 | 建议 |
|---|---|
| 前端并发上传 | 最多 3 张 |
| 普通服装照片 | 长边约 1600px |
| 尺码表、成分表 | 优先保证文字清晰，避免过度压缩 |
| 后端单图限制 | 初始建议 10MB |
| 后端解码限制 | 限制像素数量，防止异常超大图片 |
| 上传失败 | 仅重试失败图片 |
| 图片排序 | 按原始选择顺序和商品分组还原 |
| 模型输入 | 校验总图片数量、总字节及供应商限制 |

尤其需要避免：

```javascript
wx.uploadFile({
  success(res) {
    resolve(res.data.url)
  }
})
```

`res.data` 通常是字符串，应当先解析并检查状态码。

```javascript
success(res) {
  try {
    const data = JSON.parse(res.data)

    if (res.statusCode < 200 || res.statusCode >= 300) {
      reject(data)
      return
    }

    resolve(data)
  } catch (error) {
    reject(error)
  }
}
```

普通 `wx.request` 同样要检查 HTTP 状态码，不能把进入 `success` 回调等同于业务成功。

---

## 3.5 跨 Tab 盘活应该使用一次性导航意图

原方案从 Tab 2 衣橱进入 Tab 1 盘活，是小程序非常容易出问题的一个地方。

错误写法：

```javascript
wx.switchTab({
  url: '/pages/consult/index?mode=rescue&itemId=12'
})
```

建议通过 `globalData` 保存一次性导航信息。

### Tab 2

```javascript
const app = getApp()

app.globalData.consultIntent = {
  mode: 'rescue',
  wardrobeItemId: 12,
  createdAt: Date.now()
}

wx.switchTab({
  url: '/pages/consult/index',
  fail() {
    app.globalData.consultIntent = null
  }
})
```

### Tab 1

```javascript
onShow() {
  const app = getApp()
  const intent = app.globalData.consultIntent

  if (!intent) return

  app.globalData.consultIntent = null

  if (intent.mode === 'rescue') {
    this.prepareRescue(intent.wardrobeItemId)
  }
}
```

必须放在 `onShow` 中处理。Tab 页被复用时，`onLoad` 不会每次重新执行。[微信小程序页面生命周期定义](https://github.com/wechat-miniprogram/api-typings/blob/master/types/wx/lib.wx.page.d.ts)

`prepareRescue()` 还要重新检查：

- 单品是否存在。
- 是否属于当前用户。
- 是否仍然为 `idle`。
- 是否存在尚未提交的其他咨询草稿。

### 容易被忽略的体验问题

假设用户在 Tab 1 已经上传了三款 PK 图片，切换到 Tab 2 查看衣橱，随后点击盘活。

如果直接调用 `resetForm()`，用户之前上传的图片就全部消失了。

建议三种模式独立保存草稿：

```javascript
drafts: {
  single: {},
  pk: {},
  rescue: {}
}
```

跨 Tab 只切换当前模式，不清空其他模式的数据。

---

## 3.6 跨页面数据刷新规范

不建议每次 `onShow` 都重新请求所有数据。

使用简单的失效标记即可。

```javascript
globalData: {
  consultIntent: null,
  wardrobeDirty: false,
  profileDirty: false,
  sessionsDirty: false
}
```

| 操作 | 需要刷新 |
|---|---|
| 拔草成功 | 档案账本、历史记录 |
| 入库成功 | 衣橱、历史记录 |
| 终审留下 | 衣橱、历史记录 |
| 退款到账 | 衣橱、账本、避雷本 |
| 修改避雷规则 | 档案、后续新咨询上下文 |
| 盘活成功 | 衣橱、历史记录 |

页面成功重新获取数据后才清除对应标记。

个人档案修改建议首版采用明确的「保存」按钮，避免用户快速点击多个胶囊时产生乱序自动保存。

---

# 四、交给 Claude Opus 前必须补齐的接口契约

## 4.1 建立唯一的 Schema 来源

当前方案最大的问题之一，是同一个字段在页面描述、数据库、AI 输出和 API 中使用了不同名称。

| 当前方案 | 建议统一 |
|---|---|
| `detected_price`、`price` | `detected_price_fen`、`paid_price_fen`，区分识别价和实付价 |
| `saved_amount` | `amount_fen` |
| `total_amount` | `total_amount_fen` |
| `verdict_patch` | 删除 |
| `updated_verdict_card` | 保留 |
| `matched_item_ids` | 模型内部输出 |
| `matched_items` | 后端解析后的 API 输出 |
| `image_urls_json` | 数据库存储字段 |
| `image_ids` | API 请求字段 |
| `season` 逗号字符串 | `seasons: string[]` |

建议使用 Pydantic v2 定义请求和响应模型，FastAPI 导出 OpenAPI，前端严格按照导出的结构开发。

官方支持通过响应模型校验返回数据并生成对应 JSON Schema。[FastAPI 官方说明](https://fastapi.tiangolo.com/tutorial/response-model/)

不需要给原生小程序引入复杂的 TypeScript 构建流程，提交一份导出的 `openapi.json` 和真实的接口示例即可。

---

## 4.2 统一鉴款请求结构

建议单件鉴款和 PK 共用 `candidates`。

```json
{
  "request_id": "req_001",
  "mode": "pk",
  "persona": "spicy",
  "candidates": [
    {
      "candidate_id": "A",
      "image_ids": ["img_1", "img_2"],
      "note": "通勤穿",
      "price_fen": 19900
    },
    {
      "candidate_id": "B",
      "image_ids": ["img_3"],
      "note": "怕扎",
      "price_fen": 25900
    }
  ],
  "budget_fen": 30000,
  "quick_tags": ["easy_care"],
  "note": ""
}
```

模式校验规则：

| mode | 必填约束 |
|---|---|
| `single` | 恰好 1 个候选，1～4 张图 |
| `pk` | 2～3 个不同候选，每款 1～3 张图 |
| `rescue` | `wardrobe_item_id` 与上传单图二选一 |
| `verify_arrival` | `wardrobe_item_id` + 1～2 张试穿图 |

候选商品必须具有稳定 ID。

不要拿数组索引或上传完成顺序作为 PK 的商品身份。

---

## 4.3 明确 VerdictCard 的完整字段

建议在新版总方案增加一张正式字段表。

| 字段 | 类型 | 约束 |
|---|---|---|
| `mode` | enum | 四种咨询模式 |
| `verdict` | enum | 必须符合当前模式 |
| `one_liner` | string | 1～30 字 |
| `dust_prob` | integer / null | 0～100，证据不足时为 null |
| `detected_price_fen` | integer / null | 非负，PK 的价格放入候选项 |
| `deception_radar` | array | 允许空数组 |
| `wardrobe_match` | object | 始终返回 |
| `pk_comparison` | object / null | 仅 PK 模式非空 |
| `suggested_pitfalls` | string[] | 0～2 条 |
| `missing_evidence` | string[] | 缺少的判断依据 |
| `size_advice` | object / null | 尺码建议和依据 |
| `evidence_quality` | enum | `low / medium / high` |

### Verdict 必须按模式校验

```text
single
  buy | caution | run

pk
  buy | caution | all_run

verify_arrival
  keep | return | caution

rescue
  rescue_ok | declutter | caution
```

原方案的终审只有留下、退货两个 AI 结论。建议允许 `caution`。

比如用户只拍了一张非常模糊的试穿照，系统应该允许自己说「目前看不清肩线，请补一张正面自然站立照」。

### PK 比较结构必须明确

```json
{
  "winner_candidate_id": "B",
  "reason": "更符合通勤需求，且衣橱已有三件可搭单品",
  "candidates": [
    {
      "candidate_id": "A",
      "verdict": "caution",
      "detected_price_fen": 19900,
      "fit_comment": "肩线略宽",
      "care_comment": "容易起皱",
      "match_comment": "现有搭配有限"
    },
    {
      "candidate_id": "B",
      "verdict": "buy",
      "detected_price_fen": 25900,
      "fit_comment": "比例更协调",
      "care_comment": "日常打理简单",
      "match_comment": "已有三件可搭"
    }
  ]
}
```

约束：

- `all_run` 时 `winner_candidate_id = null`。
- 获胜者必须属于输入候选集合。
- 每个候选必须恰好出现一次。
- 模型不得新增不存在的选手。
- 用户仍可自主购买 AI 未推荐的选手。

---

## 4.4 衣橱匹配需要三值逻辑

这是当前方案中一个非常影响首次体验的问题。

原方案只有：

```json
{
  "is_orphan": true
}
```

假设我是一个新用户，衣橱里还没有录入任何衣服，第一次上传白衬衫，AI 马上告诉我：

> ⚠️ 孤品警告，你衣橱里暂无现成单品能搭它。

此时用户很可能拥有十条合适的裤子，只是尚未录入。

**衣橱数据不足，无法推出商品一定是孤品。**

建议改为：

```json
{
  "status": "insufficient_data",
  "matched_items": [],
  "clash_items": [],
  "styling_tips": []
}
```

最终统一枚举：

```text
matched
orphan
insufficient_data
unknown
```

| 状态 | 展示文案 |
|---|---|
| `matched` | 找到 3 件现成可搭单品 |
| `orphan` | 在已录入衣物中暂未找到合适搭配 |
| `insufficient_data` | 衣橱资料不足，暂时无法判断 |
| `unknown` | 本次未能完成衣橱匹配 |

模型只能返回现有候选集合中的 ID。

后端必须重新查询数据库并验证归属、状态、存在性，再生成前端需要的真实缩略图对象。

已经删除、退货、归档或不存在的单品，不得继续出现在推荐卡片中。

另外，第 179 行的「全量衣橱摘要索引」首版可以保留，但要设定上下文预算。当衣橱较大时，先按品类、季节、状态、颜色筛选，再发送有限候选集。无需首版就上向量数据库。

---

## 4.5 决策接口使用不同动作对应不同 Schema

以 `action` 作为 Pydantic 判别字段，分别定义请求模型。[Pydantic 判别联合类型文档](https://pydantic.dev/docs/validation/latest/concepts/unions/)

### 拔草

```json
{
  "action": "bacao",
  "expected_version": 3,
  "reference_candidate_id": "A",
  "amount_fen": 19900,
  "confirmed_pitfalls": [
    "避免粗棒针落肩毛衣"
  ]
}
```

### PK 入库

```json
{
  "action": "buy",
  "expected_version": 3,
  "choices": [
    {
      "candidate_id": "A",
      "status": "active",
      "paid_price_fen": 19900
    },
    {
      "candidate_id": "B",
      "status": "pending_verify",
      "paid_price_fen": 25900
    }
  ]
}
```

### 到货终审

```json
{
  "action": "return_arrival",
  "expected_version": 2,
  "expected_item_version": 1
}
```

目标单品直接从终审会话读取，不允许前端任意指定其他衣服。

所有请求模型统一要求：

```python
model_config = ConfigDict(
    extra="forbid",
    strict=True
)
```

可以尽早发现 `price`、`price_fen`、`amount`、`amount_fen` 混用等问题。

我用本机 Pydantic 2.12.4 验证了核心判别联合模型，3 个合法请求通过，6 个非法请求被拒绝，包括重复候选、错误金额类型、非法状态、缺失版本和多余字段。

---

## 4.6 统一错误返回格式

建议全部业务接口采用同一种错误结构。

```json
{
  "error": {
    "code": "ALREADY_DECIDED",
    "message": "本次咨询已完成决策",
    "retryable": false,
    "request_id": "req_001",
    "details": {
      "current_status": "bought"
    }
  }
}
```

| HTTP | 业务错误码 | 前端行为 |
|---|---|---|
| 400 | `INVALID_ACTION` | 提示操作不适用于当前场景 |
| 404 | `ITEM_NOT_FOUND` | 返回并刷新衣橱 |
| 409 | `ALREADY_DECIDED` | 恢复最新决策结果 |
| 409 | `VERSION_CONFLICT` | 重新获取最新数据 |
| 413 | `IMAGE_TOO_LARGE` | 提示重新选择或压缩 |
| 422 | `INVALID_INPUT` | 展示具体表单错误 |
| 429 | `RATE_LIMITED` | 延迟重试 |
| 502 | `INVALID_MODEL_OUTPUT` | 保留原数据，允许重新分析 |
| 503 | `MODEL_UNAVAILABLE` | 提示模型服务不可用 |
| 504 | `ANALYSIS_TIMEOUT` | 先查询结果，再决定重试 |

特别强调，模型返回错误 JSON 时允许进行一次受约束的修复请求，持续失败就返回明确错误。

不能为了确保页面永远有一张卡片，随意填充一个假结论。

---

## 4.7 黄金标杆尺码存在误覆盖风险

第 84 行设计了上传截图后自动提取并保存。

这里建议增加确认步骤。

用户上传的尺码表中可能同时存在：

- 身体净尺寸。
- 成衣尺寸。
- 平铺单边尺寸。
- 英寸和厘米。
- 多套尺码体系。
- 不同版型的尺码表。

推荐输出如下。

```json
{
  "target_type": "top",
  "requested_size": "M",
  "matched_size": "M",
  "measurement_type": "garment",
  "unit": "cm",
  "values": {
    "shoulder": 39,
    "bust": 96,
    "length": 58,
    "sleeve": null
  },
  "warnings": [
    "截图中未识别到袖长"
  ],
  "needs_confirmation": true
}
```

前端展示识别值与原有标杆的差异，用户确认后才更新档案。

未识别出的 `null` 字段不能覆盖原有有效数值。

同时，毒舌人格可以评价衣服的版型、价格、搭配成本，应避免对用户身体进行羞辱性评价。这个约束建议写进所有模型共用的 System Prompt。

---

## 4.8 图片与个人隐私边界

现有第 96 行直接将图片保存在 `backend/uploads`，第 101 行使用单用户默认档案。

个人本地演示可以采用这个简化方案，但一旦邀请其他人体验，必须补齐用户隔离。

最低要求：

1. 业务数据和图片均有明确的 `user_id` 归属。
2. 服务端从登录态取得用户身份，不信任前端提交的 `user_id`。
3. 禁止接收任意本地文件路径供模型读取。
4. 图片通过受控访问或短期授权地址展示。
5. 上传时验证真实图像格式、文件大小和解码像素数量。
6. 清除不必要的 EXIF 定位等元数据。
7. 不在普通应用日志中输出试穿照 Base64、完整档案和 API Key。
8. 在上传真人试穿照前说明图片将用于第三方模型分析。

尤其需要避免把整个上传目录作为永久公开静态目录。[OWASP 文件上传安全建议](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html)

如果此次项目只做个人本地 Demo，可以保留 `user_id=1`，但应明确限制运行范围，不能直接按多人生产系统发布。

---

## 4.9 Mock 初始化种子数据

原方案强调没有 API Key 时也能完整体验，这是值得保留的设计。

但建议明确两种初始化模式。

### 空白模式

```text
SEED_DEMO_DATA=false
```

初始化：

- 一个空白用户档案。
- 空衣橱。
- 空账本。
- 空避雷本。
- 空会话历史。

用于验证真实新用户体验。

### 演示模式

```text
MOCK_LLM=true
SEED_DEMO_DATA=true
```

建议准备以下固定数据。

| 类型 | 内容 | 数量 |
|---|---|---:|
| 主力衣物 | 白衬衫、牛仔裤、黑西裤、基础 T 恤、小白鞋 | 5 |
| 闲置衣物 | 花色半裙、粗针开衫 | 2 |
| 待核验 | 网购风衣 | 1 |
| 启用避雷规则 | 怕扎、懒得熨烫 | 2 |
| 关闭避雷规则 | 不喜欢高领 | 1 |
| 拔草记录 | 已确认历史金额 | 2 |
| 历史咨询 | 单件、PK、盘活、终审 | 各 1 |

所有演示图片必须真实存在，数据库中的 ID 和图片路径必须可以解析。

Mock 还应该提供可复现的固定测试场景：

```text
single_buy
single_run
pk_winner_b
pk_all_run
verify_keep
verify_return
rescue_matched
rescue_insufficient
bbox_multi
invalid_json
timeout
```

真实模型调用失败时，不能静默切换 Mock。只有明确启用了演示模式，才能返回模拟结论。

---

# 五、建议交给 Claude Opus 的最终验收清单

建议把以下内容原样纳入开发验收要求。

| 编号 | 验收场景 | 通过标准 |
|---|---|---|
| T01 | 连续点击拔草 20 次 | 仅生成一条账本记录 |
| T02 | 同一咨询先拔草再入库 | 第二次操作返回 409 |
| T03 | PK 同时购买 A、B | 创建两个独立单品 |
| T04 | A 留下、B 退货 | A 为 active，B 为 returned |
| T05 | 点击申请退货 | 退款到账前不增加金额 |
| T06 | 自动记账中途数据库异常 | 关联数据全部回滚 |
| T07 | 已关闭避雷规则再次命中 | 不自动启用 |
| T08 | 删除账本记录后重试原决策 | 不重复生成记录 |
| T09 | 空衣橱首次鉴款 | 不错误提示孤品 |
| T10 | 模型返回不存在的衣橱 ID | 不展示虚假单品 |
| T11 | BBox 六类坐标输入 | 明确格式时正确归一化 |
| T12 | BBox 格式存在多种合法解释 | 进入重新识别或人工确认 |
| T13 | 带 EXIF 旋转的竖拍照片 | 裁切位置正确 |
| T14 | 普通解释性追问 | 顶部诊断卡不变化 |
| T15 | 新尺码表改变结论 | 卡片完整替换，版本递增 |
| T16 | 连续追问，旧请求晚返回 | 不覆盖最新结果 |
| T17 | PK 九张图片，第三张上传失败 | 只重试失败图片 |
| T18 | 推理中切后台再返回 | 能找回请求或结果 |
| T19 | 衣橱跳转盘活再返回 | 不重复触发，不丢 PK 草稿 |
| T20 | 无 API Key 冷启动 | 明确显示演示模式 |
| T21 | 真实模型超时或非法 JSON | 不伪造诊断结论 |
| T22 | 第二个用户访问第一人的单品 | 拒绝访问 |

这些测试比单纯要求 Claude Opus「保证代码完整、可以运行、处理全部边界」更有约束力。

---

# 六、最终架构建议与开发顺序

目前没有必要引入 LangGraph、向量数据库、Redis、微服务或多 Agent 协作框架。

现有 FastAPI + SQLite + Pillow + AsyncOpenAI 足以承载首版业务。

建议保持以下简单分层。

```text
backend/
├── main.py
├── config.py
├── database.py
├── models.py
├── schemas/
│   ├── consult.py
│   ├── wardrobe.py
│   └── profile.py
├── routers/
│   ├── consult.py
│   ├── wardrobe.py
│   ├── profile.py
│   └── upload.py
├── services/
│   ├── decision_service.py
│   ├── consult_service.py
│   ├── image_service.py
│   ├── llm_agent.py
│   └── mock_agent.py
└── tests/
```

开发执行顺序建议调整为：

| 阶段 | 交付内容 | 验收重点 |
|---|---|---|
| Phase 1 | 数据模型、状态机、Pydantic Schema | 并发、幂等、事务、字段约束 |
| Phase 2 | Mock、上传、基础 CRUD | 无模型也可完成业务闭环 |
| Phase 3 | 微信小程序三 Tab | 草稿、导航、图片、状态同步 |
| Phase 4 | 真实 VLM 接入 | JSON、坐标、模型差异、异常处理 |
| Phase 5 | 真机联调 | 弱网、切后台、图片、长推理 |

**我的建议是先验收一条最短完整链路。**

> 上传商品图 → Mock 鉴款 → 网购入库 → 到货试穿 → 申请退货 → 确认退款 → 查看账本和避雷本 → 重复点击验证幂等。

这条链路跑通，意味着会话、衣橱、账本、避雷本、图片和前端页面之间最关键的关系已经成立。再扩展 PK、一图多件和多模型兼容，返工风险会小很多。

---

**评审结论：建议保留现有产品定位和三 Tab 交互结构，将状态机、金额口径、模型输出契约、异常恢复和验收用例补齐后，再冻结 `MASTER_PLAN v1.1`。**

本次由 Codex 独立完成评审。Antigravity 的沙箱外调用审批请求失败，沙箱内联网认证也未成功，因此未获得其复核意见。

已完成 SQLite 并发与事务原型、Pillow 坐标转换和 Pydantic 请求校验实验。未修改原始文档，尚未进行真实 VLM 调用及微信真机联调，模型裁切准确率与实际等待时间仍需实测。