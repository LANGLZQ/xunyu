"""ed2k（eDonkey/eMule）下载引擎（v1.4，学 Gopeed 的 ed2k 支持）。

实现范围（如实说明）：
- 链接解析：ed2k://|file|名|大小|哈希|/（含 |sources,ip:port| 源与
  |h=AICH| 段）、ed2k://|server|ip|port|/ 服务器链接；
- 协议：登录 ed2k 服务器 → OP_GETSOURCES 找源 → 连 peer（HELLO /
  文件名 / 文件状态 / hashset / 请求分块 / 接收数据），单 peer 顺序下载，
  一个源失败自动换下一个，已下部分保留；
- 校验：9,728,000 字节一个 chunk，chunk 的 MD4 与 hashset 对不上就丢弃
  重下；单 chunk 文件直接验文件哈希。MD4 为纯 Python 实现（OpenSSL 3
  常禁用 MD4，不能依赖 hashlib）；
- 续传：.xypart 稀疏文件 + .xyed2k.json 记录已完成 chunk；
- 限制：不做 Kad、不用 UDP、不做混淆/加密、不上传（不做种）、不处理
  LowID 回连（源是 LowID 时连不上会如实报错换源）；>4GB 文件用 64 位
  偏移的 eMule 扩展请求（OP_REQUESTPARTS_I64），未与真实 eMule 互通
  验证过——本机测试用的是本地假服务器/假 peer，只证明协议帧与流程自洽。
  服务器地址需用户自己在设置里填（迅羽不内置来路不明的服务器列表），
  或链接自带 sources 时可直接连源。
"""
from __future__ import annotations

import json
import re
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote

from app.utils import sanitize_filename

CHUNK_SIZE = 9_728_000          # ed2k chunk = 9500 KiB
BLOCK_SIZE = 180 * 1024         # 单次请求块（eMule 常用 180KB）
PROTO_EDONKEY = 0xE3
PROTO_EMULE = 0xC5

# 服务器协议 opcode
OP_LOGINREQUEST = 0x01
OP_GETSOURCES = 0x19
OP_SERVERSTATUS = 0x34
OP_SERVERMESSAGE = 0x38
OP_IDCHANGE = 0x40
OP_FOUNDSOURCES = 0x42
# peer 协议 opcode
OP_HELLO = 0x01
OP_REQUESTFILENAME = 0x58
OP_REQFILENAMEANSWER = 0x59
OP_SETREQFILEID = 0x4F
OP_FILESTATUS = 0x50
OP_HASHSETREQUEST = 0x51
OP_HASHSETANSWER = 0x52
OP_STARTUPLOADREQ = 0x54
OP_ACCEPTUPLOADREQ = 0x55
OP_CANCELTRANSFER = 0x56
OP_ENDOFDOWNLOAD = 0x49
OP_REQUESTPARTS = 0x47
OP_SENDINGPART = 0x46
OP_OUTOFPARTREQS = 0x48
OP_HELLOANSWER = 0x4C
OP_QUEUERANK = 0x5C
OP_REQUESTPARTS_I64 = 0xA3      # eMule 扩展（0xC5）
OP_SENDINGPART_I64 = 0xA2
OP_QUEUERANKING = 0x60          # eMule 扩展排队名次

# tag 类型 / 特殊 tag 名
_TAG_STRING, _TAG_UINT32, _TAG_UINT16, _TAG_UINT8 = 0x02, 0x03, 0x08, 0x09
_CT_NAME, _CT_VERSION, _CT_PORT = 0x01, 0x11, 0x0F


# ---------------- MD4（纯 Python，RFC 1320） ----------------
def _lrot(x: int, n: int) -> int:
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF


def md4(data: bytes) -> bytes:
    msg = bytearray(data)
    bit_len = (len(data) * 8) & 0xFFFFFFFFFFFFFFFF
    msg.append(0x80)
    while len(msg) % 64 != 56:
        msg.append(0)
    msg += struct.pack("<Q", bit_len)
    a, b, c, d = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476
    for off in range(0, len(msg), 64):
        x = list(struct.unpack_from("<16I", msg, off))
        aa, bb, cc, dd = a, b, c, d
        # round 1
        for i, s in enumerate([3, 7, 11, 19] * 4):
            f = (b & c) | (~b & d)
            a = _lrot((a + f + x[i]) & 0xFFFFFFFF, s)
            a, b, c, d = d, a, b, c
        # round 2
        for i, k in enumerate([0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15]):
            s = [3, 5, 9, 13][i % 4]
            f = (b & c) | (b & d) | (c & d)
            a = _lrot((a + f + x[k] + 0x5A827999) & 0xFFFFFFFF, s)
            a, b, c, d = d, a, b, c
        # round 3
        for i, k in enumerate([0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15]):
            s = [3, 9, 11, 15][i % 4]
            f = b ^ c ^ d
            a = _lrot((a + f + x[k] + 0x6ED9EBA1) & 0xFFFFFFFF, s)
            a, b, c, d = d, a, b, c
        a = (a + aa) & 0xFFFFFFFF
        b = (b + bb) & 0xFFFFFFFF
        c = (c + cc) & 0xFFFFFFFF
        d = (d + dd) & 0xFFFFFFFF
    return struct.pack("<4I", a, b, c, d)


def chunk_count(size: int) -> int:
    if size <= 0:
        return 0
    return (size + CHUNK_SIZE - 1) // CHUNK_SIZE


def chunk_range(index: int, size: int) -> tuple[int, int]:
    start = index * CHUNK_SIZE
    return start, min(start + CHUNK_SIZE, size)


def ed2k_hash_of_bytes(data: bytes) -> str:
    """小文件（测试/校验用）：按 ed2k 规则算文件哈希 hex。"""
    if len(data) <= CHUNK_SIZE:
        return md4(data).hex()
    parts = [md4(data[i:i + CHUNK_SIZE])
             for i in range(0, len(data), CHUNK_SIZE)]
    return md4(b"".join(parts)).hex()


# ---------------- 链接解析 ----------------
@dataclass
class Ed2kLink:
    name: str
    size: int
    file_hash: str                     # 32 位 hex 小写
    sources: list[tuple[str, int]] = field(default_factory=list)
    aich: str = ""

    @property
    def hash_bytes(self) -> bytes:
        return bytes.fromhex(self.file_hash)


_FILE_RE = re.compile(
    r"ed2k://\|file\|([^|]+)\|(\d+)\|([0-9a-fA-F]{32})\|(.*)", re.I | re.S)
_SERVER_RE = re.compile(r"ed2k://\|server\|([^|]+)\|(\d+)\|", re.I)


def parse_ed2k_link(text: str) -> Optional[Ed2kLink]:
    m = _FILE_RE.search(text or "")
    if not m:
        return None
    name = sanitize_filename(unquote(m.group(1).strip()))
    size = int(m.group(2))
    rest = m.group(4) or ""
    sources: list[tuple[str, int]] = []
    aich = ""
    for seg in rest.split("|"):
        seg = seg.strip()
        if seg.lower().startswith("sources,"):
            for item in seg[len("sources,"):].split(","):
                host, _, port = item.rpartition(":")
                if host and port.isdigit():
                    sources.append((host, int(port)))
        elif seg.lower().startswith("h="):
            aich = seg[2:]
    return Ed2kLink(name=name, size=size, file_hash=m.group(3).lower(),
                    sources=sources, aich=aich)


def parse_server_list(text: str) -> list[tuple[str, int]]:
    """设置里的服务器列表：每行 ip:port 或 ed2k://|server|ip|port|/ 链接。"""
    out: list[tuple[str, int]] = []
    for token in re.split(r"[\s;，,]+", (text or "").strip()):
        if not token:
            continue
        m = _SERVER_RE.search(token)
        if m:
            out.append((m.group(1), int(m.group(2))))
            continue
        host, _, port = token.rpartition(":")
        if host and port.isdigit() and 0 < int(port) < 65536:
            out.append((host, int(port)))
    # 去重保序
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


# ---------------- 协议帧 ----------------
def encode_packet(opcode: int, payload: bytes = b"",
                  proto: int = PROTO_EDONKEY) -> bytes:
    return struct.pack("<BIB", proto, len(payload) + 1, opcode) + payload


class PacketReader:
    """从 socket 增量读 ed2k 帧；recv 可注入便于测试。"""

    def __init__(self, recv: Callable[[int], bytes]):
        self._recv = recv
        self._buf = b""

    def read_packet(self) -> tuple[int, int, bytes]:
        while len(self._buf) < 6:
            chunk = self._recv(65536)
            if not chunk:
                raise ConnectionError("连接被对方关闭")
            self._buf += chunk
        proto, size = struct.unpack_from("<BI", self._buf)
        if size < 1 or size > 64 * 1024 * 1024:
            raise ConnectionError(f"协议帧大小异常：{size}")
        while len(self._buf) < 5 + size:
            chunk = self._recv(65536)
            if not chunk:
                raise ConnectionError("连接被对方关闭")
            self._buf += chunk
        opcode = self._buf[5]
        payload = self._buf[6:5 + size]
        self._buf = self._buf[5 + size:]
        return proto, opcode, payload


def encode_tag(name: int | str, value) -> bytes:
    if isinstance(name, int):
        name_bytes = struct.pack("<HB", 1, name)
    else:
        nb = name.encode()
        name_bytes = struct.pack("<H", len(nb)) + nb
    if isinstance(value, str):
        vb = value.encode()
        return bytes([_TAG_STRING]) + name_bytes + struct.pack("<H", len(vb)) + vb
    if isinstance(value, int):
        if value <= 0xFF:
            return bytes([_TAG_UINT8]) + name_bytes + struct.pack("<B", value)
        if value <= 0xFFFF:
            return bytes([_TAG_UINT16]) + name_bytes + struct.pack("<H", value)
        return bytes([_TAG_UINT32]) + name_bytes + struct.pack("<I", value)
    raise TypeError(f"不支持的 tag 值类型：{type(value)}")


def encode_tags(tags: list[tuple]) -> bytes:
    return struct.pack("<I", len(tags)) + b"".join(
        encode_tag(n, v) for n, v in tags)


def decode_tags(data: bytes, offset: int = 0) -> tuple[dict, int]:
    """解 tag 列表，返回 ({名: 值}, 新偏移)；不认识的类型跳过整段解析。"""
    if offset + 4 > len(data):
        return {}, offset
    count = struct.unpack_from("<I", data, offset)[0]
    offset += 4
    tags: dict = {}
    for _ in range(count):
        if offset + 3 > len(data):
            break
        ttype = data[offset]
        name_len = struct.unpack_from("<H", data, offset + 1)[0]
        offset += 3
        raw_name = data[offset:offset + name_len]
        offset += name_len
        name = raw_name[0] if name_len == 1 else raw_name.decode(
            "utf-8", "replace")
        try:
            if ttype == _TAG_STRING:
                vlen = struct.unpack_from("<H", data, offset)[0]
                offset += 2
                value = data[offset:offset + vlen].decode("utf-8", "replace")
                offset += vlen
            elif ttype == _TAG_UINT32:
                value = struct.unpack_from("<I", data, offset)[0]
                offset += 4
            elif ttype == _TAG_UINT16:
                value = struct.unpack_from("<H", data, offset)[0]
                offset += 2
            elif ttype == _TAG_UINT8:
                value = data[offset]
                offset += 1
            elif ttype == 0x01:  # hash 16 字节
                value = data[offset:offset + 16]
                offset += 16
            elif ttype == 0x07:  # blob
                vlen = struct.unpack_from("<I", data, offset)[0]
                offset += 4 + vlen
                value = None
            else:
                break  # 未知类型无法确定长度，停止
        except (struct.error, IndexError):
            break
        tags[name] = value
    return tags, offset


_USER_HASH = bytes.fromhex("0123456789abcdeffedcba9876543210")


def build_login(client_port: int = 4662, nick: str = "XunYu") -> bytes:
    payload = (_USER_HASH + struct.pack("<IH", 0, client_port)
               + encode_tags([(_CT_NAME, nick), (_CT_VERSION, 0x3C),
                              (_CT_PORT, client_port)]))
    return encode_packet(OP_LOGINREQUEST, payload)


def build_get_sources(link: Ed2kLink) -> bytes:
    payload = link.hash_bytes + struct.pack("<I", min(link.size, 0xFFFFFFFF))
    if link.size > 0xFFFFFFFF:
        payload += struct.pack("<Q", link.size)
    return encode_packet(OP_GETSOURCES, payload)


def parse_found_sources(payload: bytes) -> list[tuple[str, int]]:
    """OP_FOUNDSOURCES：hash16 + count u8 + 每源 ip u32 + port u16。"""
    if len(payload) < 17:
        return []
    count = payload[16]
    out = []
    off = 17
    for _ in range(count):
        if off + 6 > len(payload):
            break
        ip = socket.inet_ntoa(payload[off:off + 4])
        port = struct.unpack_from("<H", payload, off + 4)[0]
        off += 6
        if port:
            out.append((ip, port))
    return out


def build_hello(client_port: int = 4662, nick: str = "XunYu") -> bytes:
    payload = (bytes([16]) + _USER_HASH + struct.pack("<IH", 0, client_port)
               + encode_tags([(_CT_NAME, nick), (_CT_VERSION, 0x3C)])
               + struct.pack("<IH", 0, 0))
    return encode_packet(OP_HELLO, payload)


def parse_file_status(payload: bytes, n_chunks: int) -> set[int]:
    """OP_FILESTATUS：hash16 + chunk 数 u16 + 位图（LSB 先）。返回对方有的 chunk。"""
    if len(payload) < 18:
        return set(range(n_chunks))  # 无状态信息时假设全有，靠校验兜底
    count = struct.unpack_from("<H", payload, 16)[0]
    if count == 0:
        return set(range(n_chunks))
    have = set()
    bitmap = payload[18:]
    for i in range(min(count, n_chunks)):
        byte = bitmap[i // 8] if i // 8 < len(bitmap) else 0
        if byte & (1 << (i % 8)):
            have.add(i)
    return have


def build_request_parts(link: Ed2kLink,
                        blocks: list[tuple[int, int]]) -> tuple[int, bytes]:
    """请求最多 3 个块；>4GB 用 eMule 64 位扩展。返回 (proto, 帧)。"""
    blocks = (blocks + [(0, 0)] * 3)[:3]
    if link.size > 0xFFFFFFFF:
        payload = link.hash_bytes + b"".join(
            struct.pack("<Q", s) for s, _ in blocks) + b"".join(
            struct.pack("<Q", e) for _, e in blocks)
        return PROTO_EMULE, encode_packet(
            OP_REQUESTPARTS_I64, payload, PROTO_EMULE)
    payload = link.hash_bytes + b"".join(
        struct.pack("<I", s) for s, _ in blocks) + b"".join(
        struct.pack("<I", e) for _, e in blocks)
    return PROTO_EDONKEY, encode_packet(OP_REQUESTPARTS, payload)


def parse_sending_part(opcode: int, payload: bytes) -> tuple[int, bytes]:
    """OP_SENDINGPART[_I64] → (起始偏移, 数据)。"""
    if opcode == OP_SENDINGPART_I64:
        start = struct.unpack_from("<Q", payload, 16)[0]
        return start, payload[32:]
    start = struct.unpack_from("<I", payload, 16)[0]
    return start, payload[24:]


# ---------------- 下载器 ----------------
class Ed2kDownloader:
    """与 HttpDownloader 相同的回调契约：run(pause, cancel) -> 状态字符串。"""

    def __init__(self, url: str, save_dir: str, filename: str = "",
                 file_path: str = "", servers: Optional[list] = None,
                 speed_limit_kbps: int = 0, progress_cb=None, state_cb=None,
                 connect_timeout: float = 15.0, io_timeout: float = 60.0,
                 socket_factory: Optional[Callable] = None):
        self.url = url
        self.save_dir = save_dir
        self.filename = filename
        self.file_path = file_path
        self.servers = list(servers or [])
        self.speed_limit_kbps = speed_limit_kbps
        self.progress_cb = progress_cb
        self.state_cb = state_cb
        self.connect_timeout = connect_timeout
        self.io_timeout = io_timeout
        self._socket_factory = socket_factory or socket.create_connection

    def _state(self, state: str, msg: str = "") -> None:
        if self.state_cb:
            try:
                self.state_cb(state, msg)
            except Exception:  # noqa: BLE001
                pass

    def _progress(self, done: int, total: int, speed: float) -> None:
        if self.progress_cb:
            try:
                self.progress_cb(done, total, speed)
            except Exception:  # noqa: BLE001
                pass

    # ---- 源查找 ----
    def _sources_from_server(self, server, link: Ed2kLink,
                             pause, cancel) -> list[tuple[str, int]]:
        host, port = server
        sock = self._socket_factory((host, port), timeout=self.connect_timeout)
        try:
            sock.settimeout(self.io_timeout)
            reader = PacketReader(sock.recv)
            sock.sendall(build_login())
            # 等 IDCHANGE（中间可能有 SERVERMESSAGE/STATUS）
            deadline = time.monotonic() + self.io_timeout
            while time.monotonic() < deadline:
                _p, op, _pl = reader.read_packet()
                if op == OP_IDCHANGE:
                    break
            sock.sendall(build_get_sources(link))
            while time.monotonic() < deadline:
                _p, op, pl = reader.read_packet()
                if op == OP_FOUNDSOURCES:
                    return parse_found_sources(pl)
            return []
        finally:
            try:
                sock.close()
            except Exception:  # noqa: BLE001
                pass

    def find_sources(self, link: Ed2kLink, pause, cancel):
        sources = list(link.sources)
        errors = []
        for server in self.servers:
            if pause.is_set() or cancel.is_set():
                break
            try:
                got = self._sources_from_server(server, link, pause, cancel)
                for s in got:
                    if s not in sources:
                        sources.append(s)
                if sources:
                    break
            except Exception as e:  # noqa: BLE001
                errors.append(f"{server[0]}:{server[1]} {e}")
        return sources, errors

    # ---- 主流程 ----
    def run(self, pause_event: threading.Event,
            cancel_event: threading.Event) -> str:
        link = parse_ed2k_link(self.url)
        if link is None:
            self._state("failed", "不是有效的 ed2k 文件链接")
            return "failed"
        if link.size <= 0:
            self._state("failed", "ed2k 链接里文件大小为 0，无法下载")
            return "failed"
        Path(self.save_dir).mkdir(parents=True, exist_ok=True)
        name = sanitize_filename(self.filename or link.name)
        final = Path(self.file_path) if self.file_path else Path(
            self.save_dir) / name
        # 同名文件已完整存在且不是本任务续传 → 换名，避免覆盖用户文件
        part = Path(str(final) + ".xypart")
        meta_path = Path(str(final) + ".xyed2k.json")
        if final.exists() and not part.exists() and not self.file_path:
            stem, suffix = final.stem, final.suffix
            i = 1
            while final.exists():
                final = final.with_name(f"{stem} ({i}){suffix}")
                i += 1
            part = Path(str(final) + ".xypart")
            meta_path = Path(str(final) + ".xyed2k.json")
        self.file_path = str(final)

        n = chunk_count(link.size)
        done_chunks = self._load_meta(meta_path, link, part)
        if len(done_chunks) == n and part.exists():
            return self._finish(final, part, meta_path, link)
        if not link.sources and not self.servers:
            self._state(
                "failed",
                "ed2k 下载需要服务器找源：请在「设置」里填 ed2k 服务器"
                "（每行 ip:port 或 ed2k://|server|…|/ 链接），"
                "或使用自带 sources 的链接")
            return "failed"

        self._state("downloading", "正在 ed2k 服务器查找下载源…")
        sources, errors = self.find_sources(link, pause_event, cancel_event)
        if cancel_event.is_set():
            return self._cancel(part, meta_path)
        if pause_event.is_set():
            self._save_meta(meta_path, link, done_chunks)
            return "paused"
        if not sources:
            detail = ("；".join(errors[:2])) if errors else "服务器没有返回源"
            self._state("failed",
                        f"ed2k 没找到下载源（{detail}）。文件可能无人做种，"
                        "或服务器地址不可用")
            return "failed"

        last_error = ""
        for src in sources:
            if cancel_event.is_set():
                return self._cancel(part, meta_path)
            if pause_event.is_set():
                self._save_meta(meta_path, link, done_chunks)
                return "paused"
            try:
                result = self._download_from_peer(
                    src, link, final, part, meta_path, done_chunks,
                    pause_event, cancel_event)
            except Exception as e:  # noqa: BLE001
                result, last_error = "failed", f"{src[0]}:{src[1]} {e}"
            if result == "completed":
                return self._finish(final, part, meta_path, link)
            if result in ("paused", "canceled"):
                if result == "canceled":
                    return self._cancel(part, meta_path)
                self._save_meta(meta_path, link, done_chunks)
                return "paused"
            # 该源没下完/失败：保留已完成 chunk，换下一个源
            self._save_meta(meta_path, link, done_chunks)
            if len(done_chunks) == n:
                return self._finish(final, part, meta_path, link)
        self._state("failed",
                    f"ed2k 所有源都未能下完（已完成 {len(done_chunks)}/{n} 块，"
                    f"进度已保留可续传）。最后错误：{last_error or '源无可用分块'}")
        return "failed"

    def _cancel(self, part: Path, meta_path: Path) -> str:
        for p in (part, meta_path):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        self._state("canceled")
        return "canceled"

    def _finish(self, final: Path, part: Path, meta_path: Path,
                link: Ed2kLink) -> str:
        try:
            part.replace(final)
            meta_path.unlink(missing_ok=True)
        except OSError as e:
            self._state("failed", f"ed2k 下载完成但落盘失败：{e}")
            return "failed"
        self._progress(link.size, link.size, 0)
        self._state("completed", str(final))
        return "completed"

    # ---- 续传元数据 ----
    def _load_meta(self, meta_path: Path, link: Ed2kLink,
                   part: Path) -> set[int]:
        if not part.exists() or not meta_path.exists():
            return set()
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if data.get("hash") != link.file_hash or data.get("size") != link.size:
                return set()
            return {int(i) for i in data.get("done_chunks", [])
                    if 0 <= int(i) < chunk_count(link.size)}
        except (ValueError, OSError, TypeError):
            return set()

    def _save_meta(self, meta_path: Path, link: Ed2kLink,
                   done_chunks: set[int]) -> None:
        try:
            meta_path.write_text(json.dumps(
                {"hash": link.file_hash, "size": link.size,
                 "done_chunks": sorted(done_chunks)}), encoding="utf-8")
        except OSError:
            pass

    # ---- 单 peer 下载 ----
    def _download_from_peer(self, src, link, final, part, meta_path,
                            done_chunks, pause, cancel) -> str:
        n = chunk_count(link.size)
        sock = self._socket_factory(src, timeout=self.connect_timeout)
        try:
            sock.settimeout(self.io_timeout)
            reader = PacketReader(sock.recv)
            sock.sendall(build_hello())
            sock.sendall(encode_packet(OP_REQUESTFILENAME, link.hash_bytes))
            sock.sendall(encode_packet(OP_SETREQFILEID, link.hash_bytes))
            peer_chunks: Optional[set[int]] = None
            hashset: list[bytes] = []
            if n > 1:
                sock.sendall(encode_packet(OP_HASHSETREQUEST, link.hash_bytes))
            sock.sendall(encode_packet(OP_STARTUPLOADREQ, link.hash_bytes))

            # 握手阶段：收集 HELLOANSWER/FILESTATUS/HASHSETANSWER/接受上传
            accepted = False
            deadline = time.monotonic() + self.io_timeout
            while time.monotonic() < deadline and not accepted:
                if pause.is_set():
                    return "paused"
                if cancel.is_set():
                    return "canceled"
                _p, op, pl = reader.read_packet()
                if op == OP_FILESTATUS:
                    peer_chunks = parse_file_status(pl, n)
                elif op == OP_HASHSETANSWER and len(pl) >= 18:
                    count = struct.unpack_from("<H", pl, 16)[0]
                    hashset = [pl[18 + i * 16:18 + (i + 1) * 16]
                               for i in range(count)]
                elif op == OP_ACCEPTUPLOADREQ:
                    accepted = True
                elif op in (OP_QUEUERANK, OP_QUEUERANKING):
                    self._state("downloading",
                                "ed2k 源排队中，等待对方接受上传…")
                    # 继续等 ACCEPTUPLOADREQ，直到超时换源
            if not accepted:
                raise ConnectionError("对方未接受上传请求（排队超时或拒绝）")
            if peer_chunks is None:
                peer_chunks = set(range(n))
            wanted = [i for i in range(n)
                      if i not in done_chunks and i in peer_chunks]
            if not wanted:
                raise ConnectionError("该源没有迅羽还缺的分块")

            mode = "r+b" if part.exists() else "w+b"
            downloaded = sum(chunk_range(i, link.size)[1]
                             - chunk_range(i, link.size)[0]
                             for i in done_chunks)
            start_t, start_bytes = time.monotonic(), downloaded
            with open(part, mode) as fh:
                for ci in wanted:
                    if pause.is_set():
                        return "paused"
                    if cancel.is_set():
                        return "canceled"
                    ok = self._download_chunk(
                        sock, reader, link, ci, fh, pause, cancel)
                    if ok == "paused" or ok == "canceled":
                        return ok
                    if not ok:
                        raise ConnectionError(f"分块 {ci + 1}/{n} 下载中断")
                    # chunk 校验
                    cs, ce = chunk_range(ci, link.size)
                    fh.seek(cs)
                    data = fh.read(ce - cs)
                    expected = None
                    if n == 1:
                        expected = link.hash_bytes
                    elif ci < len(hashset):
                        expected = hashset[ci]
                    if expected is not None and md4(data) != expected:
                        # 坏块：不记完成，换源重下这一块
                        raise ConnectionError(
                            f"分块 {ci + 1}/{n} MD4 校验失败，已丢弃待重下")
                    done_chunks.add(ci)
                    self._save_meta(meta_path, link, done_chunks)
                    downloaded += ce - cs
                    elapsed = max(0.001, time.monotonic() - start_t)
                    self._progress(downloaded, link.size,
                                   (downloaded - start_bytes) / elapsed)
                    try:
                        sock.sendall(encode_packet(
                            OP_STARTUPLOADREQ, link.hash_bytes))
                    except OSError:
                        pass
            if len(done_chunks) == n:
                try:
                    sock.sendall(encode_packet(OP_ENDOFDOWNLOAD,
                                               link.hash_bytes))
                except OSError:
                    pass
                return "completed"
            return "failed"
        finally:
            try:
                sock.close()
            except Exception:  # noqa: BLE001
                pass

    def _download_chunk(self, sock, reader, link, ci, fh, pause, cancel):
        cs, ce = chunk_range(ci, link.size)
        blocks = []
        pos = cs
        while pos < ce:
            blocks.append((pos, min(pos + BLOCK_SIZE, ce)))
            pos += BLOCK_SIZE
        received: dict[int, int] = {}   # block 起始 -> 已收字节
        idx = 0
        while idx < len(blocks):
            if pause.is_set():
                return "paused"
            if cancel.is_set():
                return "canceled"
            batch = blocks[idx:idx + 3]
            _proto, frame = build_request_parts(link, batch)
            sock.sendall(frame)
            remaining = {s: e - s for s, e in batch}
            while any(v > 0 for v in remaining.values()):
                if pause.is_set():
                    return "paused"
                if cancel.is_set():
                    return "canceled"
                _p, op, pl = reader.read_packet()
                if op in (OP_SENDINGPART, OP_SENDINGPART_I64):
                    start, data = parse_sending_part(op, pl)
                    if not data:
                        continue
                    fh.seek(start)
                    fh.write(data)
                    fh.flush()
                    # 记账：数据可能跨块边界，按区间扣减
                    for s, e in batch:
                        overlap = max(0, min(start + len(data), e)
                                      - max(start, s))
                        if overlap:
                            remaining[s] = max(0, remaining[s] - overlap)
                    if self.speed_limit_kbps > 0:
                        time.sleep(len(data) / (self.speed_limit_kbps * 1024))
                elif op == OP_OUTOFPARTREQS:
                    return False
                elif op in (OP_QUEUERANK, OP_QUEUERANKING):
                    continue
                # 其它帧（HELLOANSWER 等迟到帧）忽略
            idx += 3
        return True
