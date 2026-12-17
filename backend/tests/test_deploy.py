"""只使用临时本地端口和空数据，验证体验包、服务进程和报表命令。"""
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_build(tmp_path):
    spec = importlib.util.spec_from_file_location("build_beta", ROOT / "deploy" / "build_beta.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    output = tmp_path / "preview"
    for url in ("http://localhost", "https://127.0.0.1", "https://admin@foo.test", "https://example.com/abc"):
        with pytest.raises(ValueError):
            builder.build(url, output)
    url = "https://wardrobe.example.com"
    builder.build(url, output)
    with pytest.raises(ValueError):
        builder.build(url, output)
    config = json.loads((output / "project.config.json").read_text(encoding="utf-8"))
    assert config["setting"]["urlCheck"] and not config["setting"]["uploadWithSourceMap"]
    assert url in (output / "utils/config.js").read_text()
    assert "127.0.0.1" in (builder.CLIENT / "utils/config.js").read_text(encoding="utf-8")
    assert not (output / "project.private.config.json").exists()
    assert not (output / "utils/config.local.js").exists()
    assert not list(output.rglob("*.env*"))
    for page in json.loads((output / "app.json").read_text(encoding="utf-8"))["pages"]:
        for ext in (".wxml", ".js", ".wxss", ".json"):
            assert (output / (page + ext)).is_file()
    for js in output.rglob("*.js"):
        source = js.read_text(encoding="utf-8")
        assert not any(secret in source for secret in ("WX_APP_SECRET", "LLM_API_KEY", "BACKUP_KEY"))


def test_local_beta_process(tmp_path):
    env = dict(os.environ, APP_ENV="beta", BETA_DATA_DIR=str(tmp_path / "data"),
               MOCK_LLM="false", SEED_DEMO_DATA="false", WX_APP_ID="wx-offline",
               WX_APP_SECRET="offline-only", INVITE_CODE="test-only-2026",
               LLM_API_KEY="unused", LLM_BASE_URL="https://unused.invalid/v1", LLM_MODEL="offline",
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--workers", "1",
                             "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
                            env=env, cwd=ROOT / "backend", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=2, trust_env=False) as client:
            until = time.monotonic() + 30
            while True:
                assert proc.poll() is None
                try:
                    health = client.get("/api/health").json()
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if time.monotonic() >= until:
                        raise
                    time.sleep(0.1)
            assert health["demo_mode"] is False and health["model"] == "offline"
            assert client.get("/api/profile", headers={"X-User-Id":"1"}).status_code == 401
            assert client.get("/docs").status_code == 404
            assert client.get("/uploads/demo/photo.jpg").status_code == 401
            assert client.post("/api/account/login", json={"code":"offline","invite":"wrong"}).status_code == 403
            assert (tmp_path / "data/beta.db").exists() and (tmp_path / "data/private").is_dir()
            raw = subprocess.check_output([sys.executable, "-m", "app.report"],
                                          env=env, cwd=ROOT / "backend", timeout=30)
            stats = json.loads(raw)
            assert stats["members"] == stats["current_month"]["calls"] == 0
    finally:
        proc.terminate()
        proc.wait(timeout=15)

def test_trial_no_external_request(tmp_path):
    from PIL import Image
    example = tmp_path / "sample.png"
    Image.new("RGB", (45, 65), "blue").save(example)
    env = dict(os.environ, PYTHONUTF8="1", LLM_BASE_URL="https://unused.invalid/v1",
               LLM_MODEL="qwen3.7-flash", LLM_API_KEY="offline")
    result = subprocess.check_output([sys.executable, "-B", "-m", "app.check_model", "bottom", str(example)],
                                     cwd=ROOT / "backend", env=env, timeout=15)
    assert "未请求模型" in result.decode()
    code = """
import httpx, json, sys
from unittest.mock import patch
from app.check_model import main

def local_response(client, request, **kwargs):
    parts = json.loads(request.content)["messages"][1]["content"]
    assert sum(p["type"] == "image_url" for p in parts) == 2
    return httpx.Response(200, request=request, json={
        "id":"offline", "created":1, "model":"offline", "object":"chat.completion",
        "choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant",
            "content":json.dumps({"one_liner":"offline","verdict":"keep"})}}],
        "usage":{"prompt_tokens":1000,"completion_tokens":100,"total_tokens":1100}})
with patch.object(httpx.Client, "send", local_response):
    main()
"""
    result = subprocess.check_output([sys.executable, "-B", "-c", code, "arrival", str(example), str(example), "--send"],
                                     cwd=ROOT / "backend", env=env, timeout=30)
    assert b'"verdict": "keep"' in result and b'"calls": 1' in result


def test_package_release_isolated_and_verified(tmp_path):
    spec = importlib.util.spec_from_file_location("package_release", ROOT / "deploy" / "package_release.py")
    packager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packager)

    # 验证安全过滤规则
    assert packager.should_include(Path("backend/.env")) is False
    assert packager.should_include(Path("backend/.env.production")) is False
    assert packager.should_include(Path("backend/.env.bak")) is False
    assert packager.should_include(Path("backend/.env.example")) is True
    assert packager.should_include(Path("backend/.env.beta.example")) is True
    assert packager.should_include(Path("backend/wardrobe.db")) is False
    assert packager.should_include(Path("backend/test.sqlite3")) is False
    assert packager.should_include(Path("backend/run.log")) is False
    assert packager.should_include(Path("backend/uploads/a.jpg")) is False
    assert packager.should_include(Path("backend/beta_data/beta.db")) is False
    assert packager.should_include(Path("backend/app/services/rag_pipeline.py")) is True

    # 在 tmp_path 打包并校验，绝不覆盖正式 build/wardrobe-beta-2.1.zip
    out_zip = tmp_path / "release-check.zip"
    count = packager.package(output=out_zip)
    assert count > 20
    manifest = packager.verify_package(out_zip)
    assert manifest["ok"] is True
    assert manifest["file_count"] == count
    assert len(manifest["sha256"]) == 64


def test_package_release_excludes_pytest_runtime_uploads(tmp_path):
    import zipfile

    spec = importlib.util.spec_from_file_location("package_release", ROOT / "deploy" / "package_release.py")
    packager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packager)

    assert packager.should_include(Path("backend/.pytest_runtime/wardrobe_acceptance_uploads/img.jpg")) is False

    out_zip = tmp_path / "release-runtime-check.zip"
    packager.package(output=out_zip)
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        leaked = [
            name for name in names
            if ".pytest_runtime" in name
            or "uploads/" in name
            or name.endswith(".db")
            or (".env" in Path(name).name and not name.endswith(".example"))
        ]
        assert "wardrobe-beta-2.1/backend/.env.example" in names
        assert "wardrobe-beta-2.1/backend/.env.beta.example" in names
    assert leaked == [], f"Release package leaked runtime/upload/db/env artifacts: {leaked[:5]}"
