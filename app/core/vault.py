"""下载凭据箱（v1.5，密码箱的契合变体）：只存下载要用的账号密码。

为什么不做通用密码箱：迅羽是下载工具，通用密码管理已有专业软件；
但 ftp/http 链接里的密码此前会明文进任务库（tasks.url），这是下载
场景真实存在的风险，所以只做「下载凭据」这一块：
- 用户设主密码后，凭据用主密码派生密钥加密存本机 settings；
- 凭据箱解锁状态下新建带密码的 ftp/http 任务，密码会被剥离出
  任务 URL 存进凭据箱，下载时在内存里临时拼回；
- 锁定/未解锁时任务会明确报错提示先解锁，不会拿匿名去硬试。

加密构造（只用标准库，诚实说明）：PBKDF2-HMAC-SHA256（60 万次）
派生密钥，HMAC-SHA256 计数器模式生成密钥流做 XOR 加密，
encrypt-then-MAC（HMAC 校验完整性，错密码/被篡改都解不开）。
这是自研组合、未经第三方安全审计，不替代专业密码管理器；
主密码忘了无法恢复（没有后门，也没有找回）。
网盘 Cookie 目前仍明文存本机数据库，不在本模块保护范围内。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from typing import Optional
from urllib.parse import quote, unquote, urlparse, urlunparse

SETTING_KEY = "credential_vault"
DEFAULT_ITERATIONS = 600_000
_MIN_MASTER_LEN = 6


class VaultError(Exception):
    pass


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def _derive(master: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    root = hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), salt, iterations, dklen=32)
    enc_key = hmac.new(root, b"xunyu-vault-enc", hashlib.sha256).digest()
    mac_key = hmac.new(root, b"xunyu-vault-mac", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"),
            hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def encrypt_blob(master: str, plaintext: bytes,
                 iterations: int = DEFAULT_ITERATIONS) -> str:
    salt = os.urandom(16)
    nonce = os.urandom(16)
    enc_key, mac_key = _derive(master, salt, iterations)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, salt + nonce + ct, hashlib.sha256).digest()
    return json.dumps({
        "v": 1, "iter": iterations,
        "salt": _b64e(salt), "nonce": _b64e(nonce),
        "ct": _b64e(ct), "mac": _b64e(tag),
    })


def decrypt_blob(master: str, blob: str) -> bytes:
    """解不开（错密码/数据损坏/被篡改）统一抛 VaultError，不泄露细节。"""
    try:
        data = json.loads(blob)
        salt, nonce = _b64d(data["salt"]), _b64d(data["nonce"])
        ct, tag = _b64d(data["ct"]), _b64d(data["mac"])
        iterations = int(data.get("iter") or DEFAULT_ITERATIONS)
    except Exception as e:  # noqa: BLE001
        raise VaultError("凭据箱数据损坏，无法读取") from e
    enc_key, mac_key = _derive(master, salt, iterations)
    expect = hmac.new(mac_key, salt + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(expect, tag):
        raise VaultError("主密码不对，或凭据箱数据已被改动")
    stream = _keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, stream))


# ---------- URL 凭据处理 ----------
def url_host_key(url: str) -> str:
    """凭据匹配键：host[:port]（小写）；无 host 返回空串。"""
    try:
        p = urlparse(url)
        host = (p.hostname or "").lower()
        if not host:
            return ""
        return f"{host}:{p.port}" if p.port else host
    except Exception:  # noqa: BLE001
        return ""


def split_url_password(url: str) -> tuple[str, str, str, str]:
    """拆出 URL 里的密码。返回 (去密码URL, host_key, username, password)。

    没有密码时原样返回，password 为空串。用户名保留在 URL 里方便辨认。
    """
    try:
        p = urlparse(url)
    except Exception:  # noqa: BLE001
        return url, "", "", ""
    if not p.password:
        return url, url_host_key(url), unquote(p.username or ""), ""
    host = p.hostname or ""
    netloc = ""
    if p.username:
        netloc += quote(unquote(p.username), safe="") + "@"
    netloc += host
    if p.port:
        netloc += f":{p.port}"
    clean = urlunparse(p._replace(netloc=netloc))
    return clean, url_host_key(url), unquote(p.username or ""), unquote(p.password)


def inject_url_password(url: str, username: str, password: str) -> str:
    """下载前在内存里把凭据拼回 URL（不落库）。"""
    p = urlparse(url)
    host = p.hostname or ""
    netloc = quote(username, safe="")
    if password:
        netloc += ":" + quote(password, safe="")
    netloc += "@" + host
    if p.port:
        netloc += f":{p.port}"
    return urlunparse(p._replace(netloc=netloc))


def redact_url(url: str) -> str:
    """展示/日志用：密码打码。"""
    clean, _host, _user, password = split_url_password(url)
    if not password:
        return url
    p = urlparse(clean)
    user = unquote(p.username or "")
    netloc = (quote(user, safe="") + ":***@" if user else "***@")
    netloc += p.hostname or ""
    if p.port:
        netloc += f":{p.port}"
    return urlunparse(p._replace(netloc=netloc))


class CredentialVault:
    """凭据箱：条目 = {host, username, password, note}。

    解锁后条目只在内存；每次增删都用主密码重新加密落库。
    db 只需要 get_setting/set_setting（方便测试用假对象）。
    """

    def __init__(self, db, iterations: int = DEFAULT_ITERATIONS):
        self.db = db
        self.iterations = iterations
        self._master: Optional[str] = None
        self._entries: list[dict] = []

    # ---------- 状态 ----------
    def exists(self) -> bool:
        return bool(self.db.get_setting(SETTING_KEY, ""))

    @property
    def unlocked(self) -> bool:
        return self._master is not None

    def create(self, master: str) -> None:
        if self.exists():
            raise VaultError("凭据箱已存在，请直接解锁（忘了主密码无法恢复）")
        self._check_master(master)
        self._master = master
        self._entries = []
        self._save()

    def unlock(self, master: str) -> None:
        blob = self.db.get_setting(SETTING_KEY, "")
        if not blob:
            raise VaultError("还没有凭据箱，请先设置主密码创建")
        raw = decrypt_blob(master, blob)  # 错密码抛 VaultError
        try:
            entries = json.loads(raw.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            raise VaultError("凭据箱内容损坏") from e
        self._master = master
        self._entries = entries if isinstance(entries, list) else []

    def lock(self) -> None:
        self._master = None
        self._entries = []

    @staticmethod
    def _check_master(master: str) -> None:
        if len(master or "") < _MIN_MASTER_LEN:
            raise VaultError(f"主密码至少 {_MIN_MASTER_LEN} 位")

    def _save(self) -> None:
        if self._master is None:
            raise VaultError("凭据箱未解锁")
        raw = json.dumps(self._entries, ensure_ascii=False).encode("utf-8")
        self.db.set_setting(
            SETTING_KEY, encrypt_blob(self._master, raw, self.iterations))

    # ---------- 条目 ----------
    def list_entries(self) -> list[dict]:
        """给 UI 看的列表：永不含密码。"""
        self._require_unlocked()
        return [{"host": e.get("host", ""), "username": e.get("username", ""),
                 "note": e.get("note", "")} for e in self._entries]

    def add_entry(self, host: str, username: str, password: str,
                  note: str = "") -> None:
        self._require_unlocked()
        host = (host or "").strip().lower()
        if "://" in host:  # 用户粘了整条链接也能认
            host = url_host_key(host)
        host = host.split("/")[0]
        if not host or not username:
            raise VaultError("主机和用户名不能为空")
        # 同 host+username 覆盖旧密码，避免堆重复条目
        self._entries = [
            e for e in self._entries
            if not (e.get("host") == host and e.get("username") == username)]
        self._entries.append({"host": host, "username": username,
                              "password": password, "note": note})
        self._save()

    def remove_entry(self, host: str, username: str) -> bool:
        self._require_unlocked()
        before = len(self._entries)
        self._entries = [
            e for e in self._entries
            if not (e.get("host") == host and e.get("username") == username)]
        if len(self._entries) != before:
            self._save()
            return True
        return False

    def find(self, host_key: str, username: str = "") -> Optional[dict]:
        """下载时按 host（+用户名）找凭据；未解锁返回 None。"""
        if not self.unlocked or not host_key:
            return None
        host_key = host_key.lower()
        cands = [e for e in self._entries if e.get("host") == host_key]
        if username:
            for e in cands:
                if e.get("username") == username:
                    return dict(e)
        return dict(cands[0]) if cands else None

    def _require_unlocked(self) -> None:
        if not self.unlocked:
            raise VaultError("凭据箱未解锁，请先在设置里输入主密码解锁")
