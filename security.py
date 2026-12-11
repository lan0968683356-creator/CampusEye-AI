"""CampusEye AI 資安模組

1. 本機存取權杖：每次啟動產生隨機權杖，其他程式或網站拿不到就無法呼叫 API
2. Windows DPAPI 加密：API 金鑰只有「這台電腦的這個 Windows 帳號」解得開
3. 防竄改稽核紀錄：每筆紀錄都包含上一筆的 SHA-256 雜湊，任何一筆被改都會被偵測
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

# ---------------------------------------------------------------------
# 一、本機存取權杖
# ---------------------------------------------------------------------
SESSION_TOKEN = secrets.token_urlsafe(32)


def token_ok(candidate: str | None) -> bool:
    """用固定時間比對，避免被用「回應時間」猜出權杖"""
    return bool(candidate) and hmac.compare_digest(candidate, SESSION_TOKEN)


# ---------------------------------------------------------------------
# 二、Windows DPAPI 加密（非 Windows 時退回只做編碼，並清楚標示）
# ---------------------------------------------------------------------
if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _ENTROPY = b"CampusEye-AI-v2"

    def _make_blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _protect(data: bytes) -> bytes:
        inp, _b1 = _make_blob(data)
        ent, _b2 = _make_blob(_ENTROPY)
        out = _Blob()
        if not _crypt32.CryptProtectData(ctypes.byref(inp), ctypes.c_wchar_p("CampusEye AI"),
                                         ctypes.byref(ent), None, None, 0, ctypes.byref(out)):
            raise OSError("DPAPI 加密失敗")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    def _unprotect(data: bytes) -> bytes:
        inp, _b1 = _make_blob(data)
        ent, _b2 = _make_blob(_ENTROPY)
        out = _Blob()
        if not _crypt32.CryptUnprotectData(ctypes.byref(inp), None, ctypes.byref(ent),
                                           None, None, 0, ctypes.byref(out)):
            raise OSError("DPAPI 解密失敗（可能是換了電腦或 Windows 帳號）")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    KEY_PROTECTION = "Windows DPAPI 加密（綁定本機帳號）"
else:
    def _protect(data: bytes) -> bytes:
        return data

    def _unprotect(data: bytes) -> bytes:
        return data

    KEY_PROTECTION = "未加密（DPAPI 只支援 Windows）"


def encrypt_secret(text: str) -> str:
    if not text:
        return ""
    prefix = "dpapi:" if os.name == "nt" else "plain:"
    return prefix + base64.b64encode(_protect(text.encode("utf-8"))).decode("ascii")


def decrypt_secret(stored: str) -> str:
    if not stored:
        return ""
    try:
        kind, payload = stored.split(":", 1)
        raw = base64.b64decode(payload)
        if kind == "dpapi":
            return _unprotect(raw).decode("utf-8") if os.name == "nt" else ""
        return raw.decode("utf-8")
    except (ValueError, OSError, UnicodeDecodeError):
        return ""


# ---------------------------------------------------------------------
# 三、防竄改稽核紀錄（雜湊鏈）
# ---------------------------------------------------------------------
GENESIS = "0" * 64


def chain_hash(prev_hash: str, ts: str, event: str, detail: str) -> str:
    material = "|".join((prev_hash, ts, event, detail)).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def append_audit(conn, ts: str, event: str, detail: str) -> str:
    row = conn.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else GENESIS
    digest = chain_hash(prev, ts, event, detail)
    conn.execute("INSERT INTO audit_log(ts, event, detail, prev_hash, hash) VALUES (?,?,?,?,?)",
                 (ts, event, detail, prev, digest))
    return digest


def verify_chain(conn) -> dict:
    rows = conn.execute("SELECT id, ts, event, detail, prev_hash, hash FROM audit_log ORDER BY id").fetchall()
    prev = GENESIS
    for r in rows:
        expected = chain_hash(prev, r["ts"], r["event"], r["detail"])
        if r["prev_hash"] != prev or r["hash"] != expected:
            return {"ok": False, "total": len(rows), "broken_id": r["id"], "broken_ts": r["ts"],
                    "message": f"第 {r['id']} 筆紀錄（{r['ts'].replace('T', ' ')}）的內容與雜湊不符，資料可能遭到竄改。"}
        prev = r["hash"]
    return {"ok": True, "total": len(rows), "broken_id": None,
            "last_hash": prev, "message": f"{len(rows)} 筆紀錄全部通過 SHA-256 雜湊鏈驗證，沒有被竄改。"}
