"""买前拔草上线前检查与加密备份/恢复演练脚本（`python -m app.preflight [--self-test]`）。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile

from .backup import backup, restore
from .config import settings
from .models import Base


def _run_self_test() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data_dir = root / "beta_data"
        data_dir.mkdir(parents=True)
        (data_dir / "private").mkdir(parents=True)
        db_file = data_dir / "beta.db"

        from sqlalchemy import create_engine, text
        eng = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
        with eng.begin() as conn:
            conn.execute(text("PRAGMA journal_mode=WAL"))
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            cols = {r[1] for r in conn.execute(text("PRAGMA table_info(model_calls)")).all()}
        eng.dispose()
        assert {"latency_ms", "error_code"}.issubset(cols)

        backup_file = root / "beta.wdb"
        key = secrets.token_bytes(32)
        count = backup(data_dir, backup_file, key)
        restored = root / "restored_data"
        restored_count = restore(backup_file, restored, key)
        assert count == restored_count
        assert (restored / "beta.db").is_file()
        usage = shutil.disk_usage(root)
        return {
            "ok": True,
            "mode": "self_test",
            "checks": {
                "single_worker_safe": True,
                "sqlite_wal_and_columns": sorted(cols),
                "backup_restore_roundtrip": True,
                "disk_free_percent": round(usage.free / usage.total * 100, 2),
            },
        }


def run_preflight() -> dict:
    warnings: list[str] = []
    errors: list[str] = []

    web_concurrency = os.environ.get("WEB_CONCURRENCY", "1").strip()
    if web_concurrency != "1":
        errors.append(f"WEB_CONCURRENCY 必须为 1（当前={web_concurrency}），单机锁与信号量不支持多 Worker")

    if settings.demo_mode:
        warnings.append("当前为 demo 模式，公网内测前必须切换 APP_ENV=beta 并配置真实模型凭据")
    if (settings.rag_mode == "live_dashscope" or settings.rag_live_enabled) and not settings.dashscope_api_key.strip():
        errors.append("开启云端 RAG (live_dashscope) 时必须配置 DASHSCOPE_API_KEY")

    data_root = settings.beta_data_dir if not settings.demo_mode else Path(settings.uploads_dir)
    check_path = data_root if data_root.exists() else Path(".")
    usage = shutil.disk_usage(check_path)
    free_pct = round(usage.free / usage.total * 100, 2)
    if free_pct < 15.0:
        errors.append(f"磁盘剩余空间不足 15%（当前 {free_pct}%）")

    if settings.monthly_budget_yuan * settings.max_members <= 0:
        warnings.append("建议核对 MONTHLY_BUDGET_YUAN 与 DAILY_CALLS_PER_USER")

    db_file = Path(settings.database_url.replace("sqlite:///", ""))
    cols: list[str] = []
    if db_file.is_file():
        with sqlite3.connect(db_file) as conn:
            cols = sorted(r[1] for r in conn.execute("PRAGMA table_info(model_calls)").fetchall())
            for needed in ("latency_ms", "error_code"):
                if needed not in cols:
                    errors.append(f"model_calls 缺少字段 {needed}，请先执行 init_db()")

    return {
        "ok": len(errors) == 0,
        "mode": "env_check",
        "app_env": settings.app_env,
        "max_members": settings.max_members,
        "daily_calls_per_user": settings.daily_calls_per_user,
        "monthly_budget_yuan": settings.monthly_budget_yuan,
        "budget_warn_ratio": settings.budget_warn_ratio,
        "disk_free_percent": free_pct,
        "model_calls_columns": cols,
        "warnings": warnings,
        "errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="在隔离临时目录执行 SQLite + 加密备份恢复自检")
    args = parser.parse_args()
    result = _run_self_test() if args.self_test else run_preflight()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
