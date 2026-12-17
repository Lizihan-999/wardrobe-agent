"""干净重打包 build/wardrobe-beta-2.1.zip：排除源码外运行时库、上传图片、.env 及缓存目录，并校验发布清单。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUT_ZIP = ROOT / "build" / "wardrobe-beta-2.1.zip"

EXCLUDE_DIRS = {
    ".git",
    ".venv",
    ".pytest_cache",
    ".pytest_runtime",
    ".mypy_cache",
    ".ruff_cache",
    ".vscode",
    ".idea",
    "__pycache__",
    "build",
    "uploads",
    "wardrobe_acceptance_uploads",
    "beta_data",
    "node_modules",
    "architecture-debates",
    "tests",
}
EXCLUDE_FILES = {".coverage", ".DS_Store", "Thumbs.db", "project.private.config.json", "MASTER_PLAN.md"}
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".sqlite", ".sqlite3", ".db", ".db-wal", ".db-shm", ".log")

REQUIRED_RELEASE_FILES = (
    "backend/app/main.py",
    "backend/app/mcp_server.py",
    "backend/app/services/rag_pipeline.py",
    "backend/app/services/context_builder.py",
    "backend/app/services/skill_registry.py",
    "backend/.env.example",
    "backend/.env.beta.example",
    "backend/openapi.json",
    "backend/app/skills/single-item-verdict/SKILL.md",
    "backend/app/skills/multi-item-pk/SKILL.md",
    "backend/app/skills/arrival-verification/SKILL.md",
    "backend/app/skills/wardrobe-rescue/SKILL.md",
    "backend/app/skills/size-chart-fit/SKILL.md",
    "backend/app/skills/multi-item-flatlay/SKILL.md",
    "backend/app/skills/consult-followup/SKILL.md",
    "backend/app/knowledge/fabrics_and_care.md",
    "backend/app/knowledge/fit_and_silhouette.md",
    "backend/app/knowledge/decision_and_pitfalls.md",
    "docs/evals/wardrobe-eval-cases.json",
    "docs/evals/ablation-wardrobe-cases.json",
    "miniprogram/app.js",
)


def should_include(rel: Path) -> bool:
    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return False
    name = rel.name
    if (name.startswith(".env") or ".env" in name) and not name.endswith(".example"):
        return False
    if name.startswith(("prompt_for_", "codex_review_")):
        return False
    if name in EXCLUDE_FILES or name.startswith("wardrobe.db") or name.endswith(EXCLUDE_SUFFIXES):
        return False
    if ".db." in name or ".sqlite." in name:
        return False
    return True


def _beta_base_url() -> str:
    raw = (os.environ.get("BETA_BASE_URL") or "https://wardrobe.example.com").strip().rstrip("/")
    if not raw.startswith("https://") or "127.0.0.1" in raw:
        raise ValueError("BETA_BASE_URL must be an HTTPS non-loopback origin")
    return raw


def verify_package(output_zip: Path) -> dict:
    output_zip = output_zip.resolve()
    if not output_zip.is_file():
        raise FileNotFoundError(f"Release zip not found: {output_zip}")

    with zipfile.ZipFile(output_zip, "r") as zf:
        raw_names = [n for n in zf.namelist() if not n.endswith("/")]
        proj_raw = zf.read("wardrobe-beta-2.1/miniprogram/project.config.json").decode("utf-8")
        cfg_raw = zf.read("wardrobe-beta-2.1/miniprogram/utils/config.js").decode("utf-8")

    prefix = "wardrobe-beta-2.1/"
    rel_paths = [n[len(prefix):] if n.startswith(prefix) else n for n in raw_names]
    rel_set = set(rel_paths)

    forbidden_hits: list[str] = []
    for rp in rel_paths:
        p = Path(rp)
        if any(part in EXCLUDE_DIRS for part in p.parts):
            forbidden_hits.append(rp)
        elif (p.name.startswith(".env") or ".env" in p.name) and not p.name.endswith(".example"):
            forbidden_hits.append(rp)
        elif p.name.endswith(EXCLUDE_SUFFIXES) or ".db." in p.name or ".sqlite." in p.name:
            forbidden_hits.append(rp)
        elif (
            p.name in EXCLUDE_FILES
            or p.name.startswith(("prompt_for_", "codex_review_"))
            or ".pytest_runtime" in rp
            or "wardrobe_acceptance_uploads" in rp
            or "project.private.config.json" in rp
        ):
            forbidden_hits.append(rp)

    if forbidden_hits:
        raise ValueError(f"Forbidden files found in release package: {forbidden_hits[:10]}")

    missing = [req for req in REQUIRED_RELEASE_FILES if req not in rel_set]
    if missing:
        raise ValueError(f"Missing required files in release package: {missing}")

    proj_cfg = json.loads(proj_raw)
    setting = proj_cfg.get("setting", {})
    if setting.get("urlCheck") is not True or setting.get("uploadWithSourceMap") is not False:
        raise ValueError("Release miniprogram/project.config.json must harden urlCheck=true and uploadWithSourceMap=false")
    if "https://" not in cfg_raw or "127.0.0.1" in cfg_raw:
        raise ValueError("Release miniprogram/utils/config.js must use HTTPS and must not contain 127.0.0.1")

    if not any(rp.startswith("backend/app/seed_assets/") for rp in rel_paths):
        raise ValueError("Missing backend/app/seed_assets/ entries in release package")

    digest = hashlib.sha256(output_zip.read_bytes()).hexdigest()
    return {
        "ok": True,
        "path": str(output_zip),
        "file_count": len(rel_paths),
        "sha256": digest,
    }


def package(output: Path = OUT_ZIP) -> int:
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    beta_url = _beta_base_url()
    count = 0
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".zip", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(ROOT.rglob("*")):
                if not item.is_file() or item.is_symlink():
                    continue
                rel = item.relative_to(ROOT)
                if not should_include(rel):
                    continue
                rel_posix = rel.as_posix()
                arcname = f"wardrobe-beta-2.1/{rel_posix}"
                if rel_posix == "miniprogram/project.config.json":
                    proj = json.loads(item.read_text(encoding="utf-8"))
                    proj.setdefault("setting", {}).update(urlCheck=True, uploadWithSourceMap=False)
                    zf.writestr(arcname, json.dumps(proj, indent=2, ensure_ascii=False) + "\n")
                elif rel_posix == "miniprogram/utils/config.js":
                    zf.writestr(arcname, f"module.exports = {{ BASE_URL: '{beta_url}' }};\n")
                else:
                    zf.write(item, arcname)
                count += 1
        if output.exists():
            output.unlink()
        tmp_path.replace(output)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return count


if __name__ == "__main__":
    n = package()
    manifest = verify_package(OUT_ZIP)
    print(f"Packaged {n} files into {OUT_ZIP} (sha256={manifest['sha256']})")
