"""用明确列出的授权图片评估真实模型。无需开服务器，不读写内测用户库。"""
import argparse
import json
import os
from pathlib import Path
import secrets
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=("top", "bottom", "single", "arrival"))
    parser.add_argument("images", nargs="+", type=Path)
    parser.add_argument("--note", default="", help="本次关注的服装问题，避免输入隐私信息")
    parser.add_argument("--send", action="store_true", help="确认素材已授权，允许发送至已配置的模型服务并计费")
    args = parser.parse_args()
    limits = {"top": (1,), "bottom": (1,), "single": (1, 2, 3, 4), "arrival": (2, 3)}
    if len(args.images) not in limits[args.task] or len(args.note) > 1200:
        parser.error("尺码表 1 张，鉴款 1 至 4 张，到货复核先原图再附 1 至 2 张试穿图。备注上限 1200 字")
    for file in args.images:
        if not file.is_file() or not 0 < file.stat().st_size <= 10 * 1024 * 1024:
            parser.error(f"文件不存在、为空或超过 10 MB，请检查 {file}")
    if not args.send:
        print("仅完成文件预检，未请求模型。已确认授权与费用后才可加 --send。")
        return
    for name in ("LLM_MODEL", "LLM_API_KEY", "LLM_BASE_URL"):
        if not os.environ.get(name):
            parser.error(f"请在进程环境中配置 {name}")

    # 一个短生命周期的独立进程，无 HTTP 服务或微信会话。单次试验最多 2 次请求。
    with tempfile.TemporaryDirectory(prefix="wardrobe-trial-") as root:
        os.environ.update(APP_ENV="beta", MOCK_LLM="false", SEED_DEMO_DATA="false", BETA_DATA_DIR=root,
                          WX_APP_ID="disabled", WX_APP_SECRET="disabled", INVITE_CODE=secrets.token_hex(16),
                          MONTHLY_BUDGET_YUAN="0.20", DAILY_CALLS_PER_USER="2")
        from .database import SessionLocal, init_db
        from .errors import BizError
        from .report import report
        from .services import image_service, llm_agent
        from .services.consult_service import _assemble_card
        init_db()
        with SessionLocal() as db:
            try:
                ids = []
                for file in args.images:
                    with file.open("rb") as f:
                        ids.append(image_service.process_upload(1, "trial", f.read(10 * 1024 * 1024 + 1), db)["image_id"])
                if args.task in ("top", "bottom"):
                    result = llm_agent.extract_size_chart(db, 1, ids[0], args.task)
                else:
                    mode = "single" if args.task == "single" else "verify_arrival"
                    candidates = ([{"candidate_id": "A", "image_ids": ids}] if mode == "single" else [
                        {"candidate_id": "原款", "image_ids": ids[:1]},
                        {"candidate_id": "实拍", "image_ids": ids[1:]}])
                    raw = llm_agent.analyze(db, 1, mode, "gentle", candidates, None, args.note)
                    result = _assemble_card(db, 1, raw, mode, candidates=candidates)
                    result["candidate_meta"] = raw["candidate_meta"]
                print(json.dumps(result, ensure_ascii=False, indent=2))
            except BizError as exc:
                raise SystemExit(f"{exc.code} {exc.message}") from None
            finally:
                print(json.dumps(report(db)["current_month"], ensure_ascii=False))


if __name__ == "__main__":
    main()
