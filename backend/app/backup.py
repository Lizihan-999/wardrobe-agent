"""停服后备份到已挂载的异机目录。恢复永远写到新目录，不覆盖运行库。"""
import argparse
import base64
from contextlib import closing
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tempfile
import zipfile

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"WDB1"
CHUNK = 1024 * 1024


def media_manifest(db_file: Path):
    with closing(sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute(
                "PRAGMA foreign_key_check").fetchone():
            raise ValueError("数据库完整性检查失败")
        if db.execute("SELECT count(*) FROM login_sessions").fetchone()[0]:
            raise ValueError("备份中不应保存有效会话")
        manifest = {}
        for path, size in db.execute("SELECT storage_path, file_size FROM uploaded_images"):
            if not re.fullmatch(r"(?:crops/)?[0-9]{8}/(?:img|crop)_[0-9a-f]{32}\.jpg", path):
                raise ValueError("图片路径不符合内测格式")
            manifest["private/" + path] = size
        return manifest


class EncryptedWriter:
    def __init__(self, file, cipher):
        self.file, self.cipher = file, cipher

    def write(self, data):
        self.file.write(self.cipher.update(data))
        return len(data)

    def flush(self):
        self.file.flush()


def backup(source, output, key):
    source, output = source.resolve(), output.resolve()
    if output.is_relative_to(source):
        raise ValueError("备份应放在数据目录以外")
    nonce = secrets.token_bytes(12)
    cipher = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(MAGIC)
    with tempfile.TemporaryDirectory(dir=source) as tmp:
        snapshot = Path(tmp) / "beta.db"
        uri = (source / "beta.db").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db, closing(sqlite3.connect(snapshot)) as copy:
            db.backup(copy)
            copy.execute("PRAGMA secure_delete=ON")
            copy.execute("DELETE FROM login_sessions")
            copy.commit()
            copy.execute("VACUUM")
        manifest = media_manifest(snapshot)
        with output.open("xb") as dest:
            try:
                dest.write(MAGIC + nonce)
                with zipfile.ZipFile(EncryptedWriter(dest, cipher), "w") as archive:
                    archive.write(snapshot, "beta.db")
                    for name, size in manifest.items():
                        path = source / name
                        if path.resolve() != path or path.stat().st_size != size:
                            raise ValueError("图片路径或大小异常，备份终止")
                        archive.write(path, name)
                dest.write(cipher.finalize() + cipher.tag)
                dest.flush()
                os.fsync(dest.fileno())
            except BaseException:
                dest.close()
                output.unlink(missing_ok=True)
                raise
    return len(manifest)


def restore(source, output, key):
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise FileExistsError("恢复目标必须是不存在的新目录")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "restored"
        stage.mkdir(mode=0o700)
        (stage / "private").mkdir()
        with source.open("rb") as src, tempfile.TemporaryFile(dir=tmp) as plain:
            if src.read(4) != MAGIC:
                raise ValueError("备份格式错误")
            nonce = src.read(12)
            remaining = src.seek(-16, 2) - 16
            cipher = Cipher(algorithms.AES(key), modes.GCM(nonce, src.read(16))).decryptor()
            cipher.authenticate_additional_data(MAGIC)
            src.seek(16)
            while remaining > 0:
                chunk = src.read(min(remaining, CHUNK))
                if not chunk:
                    raise ValueError("备份不完整")
                plain.write(cipher.update(chunk))
                remaining -= len(chunk)
            plain.write(cipher.finalize())  # 认证成功后才允许解析归档
            with zipfile.ZipFile(plain) as archive:
                def unpack(name):
                    file = stage / name
                    file.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(name) as entry, file.open("xb") as dest:
                        shutil.copyfileobj(entry, dest, CHUNK)
                    return file

                manifest = media_manifest(unpack("beta.db"))
                if len(archive.namelist()) != len(manifest) + 1:
                    raise ValueError("归档文件数量异常")
                for name, size in manifest.items():
                    if unpack(name).stat().st_size != size:
                        raise ValueError("图片不完整")
        stage.rename(output)
    return len(manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["backup", "restore"])
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    key = base64.b64decode(os.environ.get("BACKUP_KEY", ""), validate=True)
    if len(key) != 32:
        raise SystemExit("请单独配置 BACKUP_KEY（32 个随机字节的 Base64）")
    count = (backup if args.operation == "backup" else restore)(args.source, args.output, key)
    print(f"操作完成，已核对 {count} 张图片")
