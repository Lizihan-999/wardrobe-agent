from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image
from sqlalchemy.orm import Session

from .config import settings
from .models import (
    ConsultMessage,
    ConsultSession,
    PitfallRule,
    SavingRecord,
    UploadedImage,
    UserProfile,
    WardrobeItem,
)
from .services.decision_service import normalize_rule_key

_ASSETS_DIR = Path(__file__).resolve().parent / "seed_assets"

# 14 张 100% 真实衣物实拍照片（存于 app/seed_assets/，具备高信息熵与色彩丰富度，无 EXIF 隐私信息）
_IMAGES = [
    ("demo_shirt_stripe", "shirt_stripe.jpg"),
    ("demo_tee_breton", "tee_breton.jpg"),
    ("demo_pants_charcoal", "pants_charcoal.jpg"),
    ("demo_jeans_vintage", "jeans_vintage.jpg"),
    ("demo_shoes_derby", "shoes_derby.jpg"),
    ("demo_shirt_tropical", "shirt_tropical.jpg"),
    ("demo_skirt_feather", "skirt_feather.jpg"),
    ("demo_jacket_quilted", "jacket_quilted.jpg"),
    ("demo_dress_ruched", "dress_ruched.jpg"),
    ("demo_sweater_mohair", "sweater_mohair.jpg"),
    ("demo_jacket_grey", "jacket_grey.jpg"),
    ("demo_jacket_apricot", "jacket_apricot.jpg"),
    ("demo_skirt_pleated", "skirt_pleated.jpg"),
    ("demo_flatlay_3items", "flatlay_3items.jpg"),
]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def seed_demo_data(db: Session) -> None:
    # 幂等保护：若已初始化过真实买家种子数据则直接跳过，绝不重复写入
    if db.query(UploadedImage).filter(UploadedImage.user_id == 1).count() > 0:
        return
    if db.query(WardrobeItem).filter(WardrobeItem.user_id == 1).count() > 0:
        return

    demo_dir = Path(settings.uploads_dir) / "demo"
    demo_dir.mkdir(parents=True, exist_ok=True)

    images: dict[str, UploadedImage] = {}
    for image_id, filename in _IMAGES:
        src = _ASSETS_DIR / filename
        dst = demo_dir / filename
        shutil.copyfile(src, dst)
        with Image.open(dst) as im:
            w, h = im.size
        rec = UploadedImage(
            image_id=image_id,
            user_id=1,
            storage_path=f"demo/{filename}",
            image_url=f"/uploads/demo/{filename}",
            width=w,
            height=h,
            file_size=dst.stat().st_size,
        )
        db.add(rec)
        images[image_id] = rec
    db.flush()

    # 1. 真实买家画像：林小满（163cm / 53kg，梨形+溜肩，通勤久坐懒打理）
    db.add(
        UserProfile(
            user_id=1,
            height_cm=163.0,
            weight_kg=53.0,
            skin_tone="自然暖黄一白",
            body_traits_json=["梨形", "胯宽", "大腿粗", "溜肩"],
            lifestyle_prefs_json=["通勤", "久坐", "懒打理", "常逛街"],
            top_benchmark_json={
                "shoulder": 38.5,
                "bust": 94,
                "length": 57,
                "sleeve": 56,
                "note": "优衣库U系列正肩T恤M码（衣长超64cm不塞衣角压比例）",
            },
            bottom_benchmark_json={
                "waist": 67,
                "hip": 95,
                "length": 99,
                "note": "高腰直筒通勤西裤S/26码（臀围<93cm易卡档显胯）",
            },
            default_persona="spicy",
        )
    )

    # 2. 先创建衣橱前 7 件日常存量衣物（5 件常穿主力 + 2 件吃灰闲置）
    base_items_spec = [
        (
            "shirt_stripe",
            "米白细竖条纹垂感衬衫",
            "demo_shirt_stripe",
            "top",
            "米白条纹",
            ["春", "秋"],
            ["垂感免烫", "纵向延伸", "通勤主力"],
            "冷水轻柔机洗，挂干即平无需熨烫",
            "active",
            19900,
        ),
        (
            "tee_breton",
            "法式黑白横条纹正肩T恤",
            "demo_tee_breton",
            "top",
            "黑白条纹",
            ["春", "夏", "秋"],
            ["正肩修饰溜肩", "纯棉透气", "高腰百搭"],
            "反面机洗防领口松弛",
            "active",
            12900,
        ),
        (
            "pants_charcoal",
            "高腰炭灰垂感九分直筒西裤",
            "demo_pants_charcoal",
            "bottom",
            "炭灰色",
            ["春", "秋", "冬"],
            ["遮胯显直", "抗皱西装料", "久坐不起褶"],
            "可机洗免烫，折痕持久",
            "active",
            29900,
        ),
        (
            "jeans_vintage",
            "高腰复古深蓝水洗直筒牛仔裤",
            "demo_jeans_vintage",
            "bottom",
            "复古深蓝",
            ["春", "秋", "冬"],
            ["硬挺丹宁", "修饰腿型", "不贴大腿"],
            "深浅分洗，反面晾晒防褪色",
            "active",
            25900,
        ),
        (
            "shoes_derby",
            "黑色真皮通勤德比单鞋",
            "demo_shoes_derby",
            "shoes_acc",
            "黑色",
            ["春", "秋", "冬"],
            ["头层牛皮", "通勤暴走", "利落收脚踝"],
            "干布擦拭，定期护革油保养",
            "active",
            39900,
        ),
        (
            "shirt_tropical",
            "海岛度假椰林印花短袖花衬衫",
            "demo_shirt_tropical",
            "top",
            "白底彩印",
            ["夏"],
            ["旅游冲动购入", "高饱和大印花", "单穿难进办公室"],
            "冷水手洗或装洗护袋轻柔洗",
            "idle",
            18900,
        ),
        (
            "skirt_feather",
            "黑色羽毛流苏肌理短半裙",
            "demo_skirt_feather",
            "bottom",
            "黑色",
            ["秋", "冬"],
            ["博主种草款", "横向蓬松流苏", "日常略浮夸"],
            "仅限轻柔手洗，不可烘干防掉毛",
            "idle",
            23900,
        ),
    ]

    w_map: dict[str, WardrobeItem] = {}
    for key, name, img_id, cat, color, seasons, tags, care, st, price in base_items_spec:
        item = WardrobeItem(
            user_id=1,
            name=name,
            image_id=img_id,
            image_url=images[img_id].image_url,
            category=cat,
            color=color,
            seasons_json=seasons,
            tags_json=tags,
            care_note=care,
            status=st,
            paid_price_fen=price,
            version=1,
        )
        db.add(item)
        w_map[key] = item
    db.flush()

    def _item_min(it: WardrobeItem) -> dict:
        return {
            "id": it.id,
            "name": it.name,
            "image_url": it.image_url,
            "category": it.category,
            "color": it.color,
            "status": it.status,
        }

    now = _now()

    # 3. 案例 1：单件毒舌拔草（已拔草省 ¥329.00）
    s1_card = {
        "mode": "single",
        "verdict": "run",
        "one_liner": "重度落肩+粗棒针织横向膨胀感强，高腈纶混纺穿三次必起球",
        "dust_prob": 88,
        "detected_price_fen": 32900,
        "evidence_quality": "high",
        "missing_evidence": [],
        "size_advice": {
            "recommended_size": "不建议选码",
            "comparison_note": "均码肩线掉至大臂中段（落肩宽56cm，远超你38.5cm正肩标尺），衣长66cm且下摆厚重无法塞衣角，会严重压缩下半身比例",
        },
        "deception_radar": [
            {
                "dimension": "版型猫腻",
                "risk_level": "high",
                "detail": "挂拍可见袖笼宽大且无肩点支撑，粗针花纱织法自带横向膨胀感，日常站直穿极显上半身厚重",
            },
            {
                "dimension": "面料洗护",
                "risk_level": "high",
                "detail": "表面浮毛松散，典型高比例腈纶+涤纶混纺，腋下与袖口摩擦两三次即结球起静电，¥329溢价严重",
            },
            {
                "dimension": "久坐通勤适配",
                "risk_level": "medium",
                "detail": "宽松蝙蝠袖外穿大衣或羽绒服会卡在袖管里鼓包，办公室穿脱极不便",
            },
        ],
        "wardrobe_match": {
            "status": "matched",
            "matched_items": [_item_min(w_map["jeans_vintage"])],
            "clash_items": [],
            "styling_tips": ["仅能勉强配硬挺深蓝直筒牛仔裤，无法塞衣角且外搭受限，实穿率极低"],
        },
        "pk_comparison": None,
        "suggested_pitfalls": [
            "重度落肩+粗棒针毛衣压肩线，显上半身厚重",
            "高腈纶混纺针织穿三次必起球静电，质感显廉价",
        ],
    }
    s1 = ConsultSession(
        user_id=1,
        request_id="seed_req_case1_mohair",
        mode="single",
        persona="spicy",
        title="网红紫粉重度落肩粗针毛衣鉴款",
        cover_image_url=images["demo_sweater_mohair"].image_url,
        input_payload_json={
            "request_id": "seed_req_case1_mohair",
            "mode": "single",
            "persona": "spicy",
            "candidates": [
                {
                    "candidate_id": "A",
                    "image_ids": ["demo_sweater_mohair"],
                    "note": "网红韩系紫粉粗针落肩毛衣，标价329元",
                    "price_fen": 32900,
                    "_image_urls": [images["demo_sweater_mohair"].image_url],
                }
            ],
            "candidate_meta": {"A": {"name": "紫粉落肩粗针毛衣", "category": "top", "color": "紫粉色"}},
            "candidate_image_urls": {"A": images["demo_sweater_mohair"].image_url},
            "wardrobe_item_id": None,
            "quick_tags": ["挂拍看值不值", "懒得打理怕吃灰"],
            "note": "刷小红书种草的韩系毛衣，329元值不值得入？",
        },
        verdict_card_json=s1_card,
        verdict_revision=1,
        decision_status="bacao",
        decision_payload_json={
            "action": "bacao",
            "reference_candidate_id": "A",
            "amount_fen": 32900,
            "item_title": "网红紫粉重度落肩粗针毛衣",
        },
        version=2,
        decided_at=now - timedelta(days=6),
        created_at=now - timedelta(days=6, hours=1),
        updated_at=now - timedelta(days=6),
    )
    db.add(s1)
    db.flush()
    db.add_all(
        [
            ConsultMessage(
                session_id=s1.id,
                role="user",
                content="挂拍看值不值 懒得打理怕吃灰 刷小红书种草的韩系毛衣，329元值不值得入？",
                image_urls_json=[images["demo_sweater_mohair"].image_url],
                created_at=now - timedelta(days=6, hours=1),
            ),
            ConsultMessage(
                session_id=s1.id,
                role="assistant",
                content=s1_card["one_liner"],
                image_urls_json=[],
                verdict_revision_after=1,
                created_at=now - timedelta(days=6, minutes=59),
            ),
            ConsultMessage(
                session_id=s1.id,
                role="user",
                content="店家发了张券折后199元，买来周末配阔腿裤随便穿穿也不行吗？",
                image_urls_json=[],
                created_at=now - timedelta(days=6, minutes=40),
            ),
            ConsultMessage(
                session_id=s1.id,
                role="assistant",
                content="就算降到199元也别入：下摆厚重塞不进裤腰，配阔腿裤会变成『上宽下宽』完全吞没腰线；而且高腈纶起球后显旧感极强，穿两次就会塞进衣柜底层吃灰。",
                image_urls_json=[],
                verdict_revision_after=None,
                created_at=now - timedelta(days=6, minutes=39),
            ),
        ]
    )

    # 4. 案例 2：三款春装通勤外套 PK（已选 B 款入手，进入衣橱 #8 pending_verify 待收货核验）
    s2_card = {
        "mode": "pk",
        "verdict": "buy",
        "one_liner": "B款正肩菱格纹立挺免烫，最能修饰肩线且与你衣橱4件主力绝配",
        "dust_prob": 20,
        "detected_price_fen": None,
        "evidence_quality": "high",
        "missing_evidence": [],
        "size_advice": {
            "recommended_size": "B款选 M 码",
            "comparison_note": "B款正肩肩宽40cm（刚好容纳内搭衬衫且撑起肩线），衣长62cm不遮臀胯最利落",
        },
        "deception_radar": [
            {
                "dimension": "面料洗护",
                "risk_level": "high",
                "detail": "C款杏色薄外套平铺图肉眼可见袖管与门襟全是软塌折痕，久坐通勤半天即皱成咸菜，违反你『懒打理』习惯",
            },
            {
                "dimension": "比例与肩线",
                "risk_level": "medium",
                "detail": "A款运动风高立领拉上拉链易显得脖子局促，且下摆收口刚好卡在胯骨最宽处",
            },
        ],
        "wardrobe_match": {
            "status": "matched",
            "matched_items": [
                _item_min(w_map["tee_breton"]),
                _item_min(w_map["shirt_stripe"]),
                _item_min(w_map["pants_charcoal"]),
                _item_min(w_map["jeans_vintage"]),
            ],
            "clash_items": [],
            "styling_tips": ["B款松石绿菱格纹内搭黑白条纹T或米白竖条纹衬衫，下配高腰炭灰西裤或深蓝直筒牛仔裤，通勤干练又有复古层次"],
        },
        "pk_comparison": {
            "winner_candidate_id": "B",
            "reason": "B款绗缝肌理自带挺括正肩，抗皱免打理，衣长与色系能无缝衔接你现有的全部主力下装",
            "candidates": [
                {
                    "candidate_id": "A",
                    "verdict": "caution",
                    "detected_price_fen": 35900,
                    "fit_comment": "高立领偏运动局促，下摆微收易卡胯部",
                    "care_comment": "化纤防风料好洗，但质感偏户外冲锋衣",
                    "match_comment": "配牛仔裤尚可，配西裤和衬衫风格割裂",
                },
                {
                    "candidate_id": "B",
                    "verdict": "buy",
                    "detected_price_fen": 42900,
                    "fit_comment": "正肩剪裁精准修饰溜肩，直身微阔不卡臀胯",
                    "care_comment": "菱格绗缝定型抗皱，机洗晾干无需熨烫",
                    "match_comment": "可与衣橱4件主力单品自由组出3套通勤Look",
                },
                {
                    "candidate_id": "C",
                    "verdict": "run",
                    "detected_price_fen": 26900,
                    "fit_comment": "无骨软塌落肩，撑不起精神气",
                    "care_comment": "薄人棉混纺极度易皱，挂拍已满身折痕",
                    "match_comment": "杏黄色接近肤色，对暖黄皮不够提亮",
                },
            ],
        },
        "suggested_pitfalls": [],
    }
    s2 = ConsultSession(
        user_id=1,
        request_id="seed_req_case2_pk_jackets",
        mode="pk",
        persona="spicy",
        title="春装通勤薄外套三选一 PK",
        cover_image_url=images["demo_jacket_quilted"].image_url,
        input_payload_json={
            "request_id": "seed_req_case2_pk_jackets",
            "mode": "pk",
            "persona": "spicy",
            "candidates": [
                {
                    "candidate_id": "A",
                    "image_ids": ["demo_jacket_grey"],
                    "note": "浅灰立领短夹克",
                    "price_fen": 35900,
                    "_image_urls": [images["demo_jacket_grey"].image_url],
                },
                {
                    "candidate_id": "B",
                    "image_ids": ["demo_jacket_quilted"],
                    "note": "松石绿菱格纹正肩夹克",
                    "price_fen": 42900,
                    "_image_urls": [images["demo_jacket_quilted"].image_url],
                },
                {
                    "candidate_id": "C",
                    "image_ids": ["demo_jacket_apricot"],
                    "note": "杏色薄款休闲衬衫外套",
                    "price_fen": 26900,
                    "_image_urls": [images["demo_jacket_apricot"].image_url],
                },
            ],
            "candidate_meta": {
                "A": {"name": "浅灰立领短夹克", "category": "outer", "color": "浅灰色"},
                "B": {"name": "松石绿菱格纹正肩夹克", "category": "outer", "color": "松石绿"},
                "C": {"name": "杏色薄款休闲衬衫外套", "category": "outer", "color": "杏黄色"},
            },
            "candidate_image_urls": {
                "A": images["demo_jacket_grey"].image_url,
                "B": images["demo_jacket_quilted"].image_url,
                "C": images["demo_jacket_apricot"].image_url,
            },
            "wardrobe_item_id": None,
            "quick_tags": ["通勤穿", "懒得打理怕吃灰"],
            "note": "换季想买一件早晚温差通勤穿的外套，纠结这三件选谁",
        },
        verdict_card_json=s2_card,
        verdict_revision=1,
        decision_status="bought",
        decision_payload_json={
            "action": "buy",
            "choices": [{"candidate_id": "B", "status": "pending_verify", "paid_price_fen": 42900}],
        },
        version=2,
        decided_at=now - timedelta(days=2),
        created_at=now - timedelta(days=2, hours=2),
        updated_at=now - timedelta(days=2),
    )
    db.add(s2)
    db.flush()

    # 衣橱 #8：由 PK 案例胜出款 B 入库的待收货 7 天核验单品（严格绑定 source_session_id 与 candidate_id='B'）
    deadline_str = (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%Y-%m-%d")
    item_jacket_b = WardrobeItem(
        user_id=1,
        name="松石绿菱格纹正肩轻薄夹克",
        image_id="demo_jacket_quilted",
        image_url=images["demo_jacket_quilted"].image_url,
        category="outer",
        color="松石绿",
        seasons_json=["春", "秋"],
        tags_json=["正肩挺括", "绗缝抗皱", "PK胜出待试穿"],
        care_note="拉好拉链反面机洗，悬挂晾干",
        status="pending_verify",
        paid_price_fen=42900,
        source_session_id=s2.id,
        candidate_id="B",
        return_deadline=deadline_str,
        version=1,
    )
    db.add(item_jacket_b)
    db.add_all(
        [
            ConsultMessage(
                session_id=s2.id,
                role="user",
                content="通勤穿 懒得打理怕吃灰 换季想买一件早晚温差通勤穿的外套，纠结这三件选谁",
                image_urls_json=[
                    images["demo_jacket_grey"].image_url,
                    images["demo_jacket_quilted"].image_url,
                    images["demo_jacket_apricot"].image_url,
                ],
                created_at=now - timedelta(days=2, hours=2),
            ),
            ConsultMessage(
                session_id=s2.id,
                role="assistant",
                content=s2_card["one_liner"],
                image_urls_json=[],
                verdict_revision_after=1,
                created_at=now - timedelta(days=2, hours=1, minutes=59),
            ),
        ]
    )

    # 5. 衣橱 #9（已退货连衣裙实体）+ 案例 3：到货 7 天无理由试穿终审（已退货止损 ¥268.00）
    item_returned_dress = WardrobeItem(
        user_id=1,
        name="裸粉色腰腹褶皱贴身无袖连衣裙",
        image_id="demo_dress_ruched",
        image_url=images["demo_dress_ruched"].image_url,
        category="dress",
        color="裸粉色",
        seasons_json=["夏"],
        tags_json=["直播间冲动购入", "腰腹横向抽褶", "薄弹力贴身"],
        care_note="需手洗熨烫",
        status="returned",
        paid_price_fen=26800,
        source_session_id=None,
        candidate_id=None,
        return_deadline=None,
        version=2,
    )
    db.add(item_returned_dress)
    db.flush()

    s3_card = {
        "mode": "verify_arrival",
        "verdict": "return",
        "one_liner": "腰腹密集横向抽褶放大腹部体量，无内衬薄料紧贴臀胯，趁7天无理由果断退",
        "dust_prob": 92,
        "detected_price_fen": 26800,
        "evidence_quality": "high",
        "missing_evidence": [],
        "size_advice": {
            "recommended_size": "版型硬伤，换大一码也无效",
            "comparison_note": "裙身臀围平铺仅90cm（小于你95cm下装合身标尺），走动时会向上缩并紧勒胯部线条",
        },
        "deception_radar": [
            {
                "dimension": "版型与剪裁",
                "risk_level": "high",
                "detail": "卖家秀靠侧身凹造型把褶皱拉成斜线；自然站立或久坐后腰腹横向堆褶，视觉显厚且毫无修饰力",
            },
            {
                "dimension": "面料质感",
                "risk_level": "high",
                "detail": "单层薄针织无顺滑内衬，极易透出内衣痕迹且起静电贴腿，实物不值¥268",
            },
        ],
        "wardrobe_match": {
            "status": "matched",
            "matched_items": [_item_min(w_map["shoes_derby"])],
            "clash_items": [],
            "styling_tips": ["除非外披长西装完全遮住腰臀，否则单穿出门心理负担重，大概率压箱底"],
        },
        "pk_comparison": None,
        "suggested_pitfalls": ["腰腹横向抽褶+薄贴身包臀裙版型容易突出腰腹与胯部轮廓"],
    }
    s3 = ConsultSession(
        user_id=1,
        request_id="seed_req_case3_arrival_dress",
        mode="verify_arrival",
        persona="spicy",
        title="裸粉褶皱贴身连衣裙·到货7天终审",
        cover_image_url=images["demo_dress_ruched"].image_url,
        input_payload_json={
            "request_id": "seed_req_case3_arrival_dress",
            "wardrobe_item_id": item_returned_dress.id,
            "original_image_url": images["demo_dress_ruched"].image_url,
            "tryon_image_ids": ["demo_dress_ruched"],
            "tryon_image_urls": [images["demo_dress_ruched"].image_url],
            "persona": "spicy",
            "note": "快递刚到拆开看实物面料好薄，腰那里一圈褶皱感觉怪怪的，留还是退？",
        },
        verdict_card_json=s3_card,
        verdict_revision=1,
        decision_status="returned",
        decision_payload_json={"action": "return_arrival", "amount_fen": 26800},
        target_item_id=item_returned_dress.id,
        version=2,
        decided_at=now - timedelta(days=4),
        created_at=now - timedelta(days=4, hours=1),
        updated_at=now - timedelta(days=4),
    )
    db.add(s3)
    db.flush()
    db.add_all(
        [
            ConsultMessage(
                session_id=s3.id,
                role="user",
                content="快递刚到拆开看实物面料好薄，腰那里一圈褶皱感觉怪怪的，留还是退？",
                image_urls_json=[images["demo_dress_ruched"].image_url],
                created_at=now - timedelta(days=4, hours=1),
            ),
            ConsultMessage(
                session_id=s3.id,
                role="assistant",
                content=s3_card["one_liner"],
                image_urls_json=[],
                verdict_revision_after=1,
                created_at=now - timedelta(days=4, minutes=58),
            ),
        ]
    )

    # 6. 案例 4：吃灰旧衣盘活（保持 pending 状态，目标花衬衫保持 idle，供用户在小程序直接交互体验！）
    s4_card = {
        "mode": "rescue",
        "verdict": "rescue_ok",
        "one_liner": "别扣满单穿！解开扣子当夏日防晒薄外搭，用高腰炭灰西裤压住高饱和印花",
        "dust_prob": 28,
        "detected_price_fen": 18900,
        "evidence_quality": "high",
        "missing_evidence": [],
        "size_advice": {
            "recommended_size": "当前尺码可做宽松外搭",
            "comparison_note": "敞开穿可在视觉上切出中间纵向窄条，弱化宽大短袖的膨胀感",
        },
        "deception_radar": [
            {
                "dimension": "吃灰病根诊断",
                "risk_level": "medium",
                "detail": "全身大面积椰林彩印若扣满单穿，视觉重心杂乱且度假感过重，确实难穿进日常商圈或通勤地铁",
            }
        ],
        "wardrobe_match": {
            "status": "matched",
            "matched_items": [
                _item_min(w_map["pants_charcoal"]),
                _item_min(w_map["jeans_vintage"]),
                _item_min(w_map["shoes_derby"]),
            ],
            "clash_items": [],
            "styling_tips": [
                "方案1（周末看展逛街）：内搭纯白背心/打底，花衬衫全敞开或下摆在67cm高腰线处打结，配高腰复古深蓝直筒牛仔裤，把花色面积控制在35%以内",
                "方案2（周五轻通勤）：花衬衫只扣中间两颗扣子，下摆全部塞进高腰炭灰垂感九分西裤，脚踩黑色真皮德比鞋，用沉稳中性色中和热带印花",
            ],
        },
        "pk_comparison": None,
        "suggested_pitfalls": [],
    }
    s4 = ConsultSession(
        user_id=1,
        request_id="seed_req_case4_rescue_tropical",
        mode="rescue",
        persona="gentle",
        title="旅游冲动买回吃灰的椰林印花衬衫盘活",
        cover_image_url=images["demo_shirt_tropical"].image_url,
        input_payload_json={
            "request_id": "seed_req_case4_rescue_tropical",
            "mode": "rescue",
            "persona": "gentle",
            "candidates": [
                {
                    "candidate_id": "A",
                    "image_ids": ["demo_shirt_tropical"],
                    "note": w_map["shirt_tropical"].name,
                    "price_fen": 18900,
                    "_image_urls": [images["demo_shirt_tropical"].image_url],
                }
            ],
            "candidate_meta": {"A": {"name": w_map["shirt_tropical"].name, "category": "top", "color": "白底彩印"}},
            "candidate_image_urls": {"A": images["demo_shirt_tropical"].image_url},
            "wardrobe_item_id": w_map["shirt_tropical"].id,
            "quick_tags": ["常逛街", "懒得打理怕吃灰"],
            "note": "去年去三亚旅游冲动买的，回城后挂衣柜半年一次没穿过，还能怎么搭？",
        },
        verdict_card_json=s4_card,
        verdict_revision=1,
        decision_status="pending",
        target_item_id=w_map["shirt_tropical"].id,
        version=1,
        created_at=now - timedelta(hours=5),
        updated_at=now - timedelta(hours=5),
    )
    db.add(s4)
    db.flush()
    db.add_all(
        [
            ConsultMessage(
                session_id=s4.id,
                role="user",
                content="去年去三亚旅游冲动买的，回城后挂衣柜半年一次没穿过，还能怎么搭？",
                image_urls_json=[images["demo_shirt_tropical"].image_url],
                created_at=now - timedelta(hours=5),
            ),
            ConsultMessage(
                session_id=s4.id,
                role="assistant",
                content=s4_card["one_liner"],
                image_urls_json=[],
                verdict_revision_after=1,
                created_at=now - timedelta(hours=4, minutes=59),
            ),
        ]
    )

    # 7. 专属避雷本（4 条启用 + 1 条手动关闭，严格遵循“对衣不对人”原则）
    pitfalls_spec = [
        ("重度落肩+粗棒针毛衣压肩线，显上半身厚重", "bacao", s1.id, True),
        ("高腈纶混纺针织穿三次必起球静电，质感显廉价", "bacao", s1.id, True),
        ("腰腹横向抽褶+薄贴身包臀裙版型容易突出腰腹与胯部轮廓", "return", s3.id, True),
        ("薄软纯亚麻/人棉久坐起身全是死褶，懒打理必吃灰", "manual", None, True),
        ("不喜欢紧身高领毛衣", "manual", None, False),
    ]
    for text, src, sid, active in pitfalls_spec:
        db.add(
            PitfallRule(
                user_id=1,
                rule_key=normalize_rule_key(text),
                rule_text=text,
                source=src,
                source_session_id=sid,
                is_active=active,
            )
        )

    # 8. 省钱账本（2 条真实决策关联记录：拔草 32900 分 + 退货 26800 分 = 59700 分 / ¥597.00）
    db.add_all(
        [
            SavingRecord(
                user_id=1,
                item_title="网红紫粉重度落肩粗针毛衣",
                image_url=images["demo_sweater_mohair"].image_url,
                amount_fen=32900,
                reason="重度落肩+高腈纶混纺易起球显厚重，买前成功劝退",
                record_type="bacao",
                source="decision",
                session_id=s1.id,
                wardrobe_item_id=None,
                created_at=now - timedelta(days=6),
            ),
            SavingRecord(
                user_id=1,
                item_title="裸粉色腰腹褶皱贴身无袖连衣裙",
                image_url=images["demo_dress_ruched"].image_url,
                amount_fen=26800,
                reason="实物单层薄透且腰腹横向堆褶，7天无理由退货止损",
                record_type="return",
                source="decision",
                session_id=s3.id,
                wardrobe_item_id=item_returned_dress.id,
                created_at=now - timedelta(days=4),
            ),
        ]
    )
    db.commit()
