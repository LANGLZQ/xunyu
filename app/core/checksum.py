"""文件校验和（v1.6，学 aria2/AB/XDM）：MD5/SHA-1/SHA-256/SHA-512。

按期望哈希长度自动识别算法；分块读取，大文件不占内存。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

_ALGO_BY_LEN = {32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


def algo_for_hash(expected: str) -> str:
    """期望哈希 → 算法名；格式不对返回 ''。"""
    expected = (expected or "").strip()
    if not _HEX_RE.match(expected):
        return ""
    return _ALGO_BY_LEN.get(len(expected), "")


def is_valid_sha256(value: str) -> bool:
    return algo_for_hash(value) == "sha256"


def compute_hash(path: str | Path, algo: str = "sha256",
                 chunk: int = 1024 * 1024) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for buf in iter(lambda: f.read(chunk), b""):
            h.update(buf)
    return h.hexdigest()


def verify_file(path: str | Path, expected: str) -> tuple[bool, str, str]:
    """返回 (是否一致, 算法, 实际哈希)。期望格式不对抛 ValueError。"""
    algo = algo_for_hash(expected)
    if not algo:
        raise ValueError(
            "哈希格式不对：请粘贴 MD5(32位)/SHA-1(40位)/"
            "SHA-256(64位)/SHA-512(128位) 十六进制哈希")
    actual = compute_hash(path, algo)
    return actual == expected.strip().lower(), algo, actual
