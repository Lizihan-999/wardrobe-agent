"""生成全新的微信体验版导入目录。只复制小程序运行所需文件。"""
import argparse
import json
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlsplit

CLIENT = Path(__file__).resolve().parents[1] / "miniprogram"


def normalize_https_origin(url: str) -> str:
    raw = (url or "").strip()
    parsed = urlsplit(raw)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise ValueError("请输入 HTTPS 域名，不含末尾斜杠、用户名或路径")
    host = parsed.hostname.lower()
    if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
        raise ValueError("请输入合法 HTTPS 域名，不含 IP 或无效字符")
    if host.endswith((".local", ".localhost", ".internal")):
        raise ValueError("体验版需要可供真机访问的域名")
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        raise ValueError("端口号必须位于 1 到 65535 之间")
    return f"https://{host}:{parsed.port}" if parsed.port else f"https://{host}"


def build(url, output, appid=None):
    url = normalize_https_origin(url)
    project = json.loads((CLIENT / "project.config.json").read_text(encoding="utf-8"))
    if appid is not None:
        project["appid"] = appid
    if not re.fullmatch(r"wx[0-9a-f]{16}", project["appid"]):
        raise ValueError("请用 --appid 指定微信小程序 AppID")
    project["setting"].update(urlCheck=True, uploadWithSourceMap=False)
    output = output.resolve()
    if output.exists() or output.is_relative_to(CLIENT):
        raise ValueError("请选择源码目录外的新位置")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        dest = Path(tmp) / "miniprogram"
        for f in CLIENT.rglob("*"):
            rel = f.relative_to(CLIENT)
            if not f.is_file() or f.is_symlink() or any(p.startswith(".") for p in rel.parts):
                continue
            if rel.parts[0] not in ("pages", "components", "assets") and rel.as_posix() not in (
                    "app.js", "app.json", "app.wxss", "sitemap.json", "utils/api.js", "utils/format.js"):
                continue
            if f.suffix not in (".js", ".wxml", ".wxss", ".json", ".png"):
                continue
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dest / rel)
        (dest / "utils/config.js").write_text("module.exports = { BASE_URL: '" + url + "' };\n", encoding="utf-8")
        (dest / "project.config.json").write_text(json.dumps(project, indent=2, ensure_ascii=False), encoding="utf-8")
        dest.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("output", type=Path)
    parser.add_argument("--appid", help="仅写入新体验版目录，默认沿用项目 AppID")
    args = parser.parse_args()
    build(args.url, args.output, args.appid)
    print("已生成本地体验版目录，尚未上传", args.output.resolve())
