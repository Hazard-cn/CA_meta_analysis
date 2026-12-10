"""Environment first; optional Windows DPAPI store, never a plaintext key file."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import getpass
import os
from pathlib import Path
import re
import sys

STORE = Path(__file__).resolve().parent / ".local" / "deepseek_key.dpapi"


class Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def crypt(data: bytes, decrypt=False) -> bytes:
    if os.name != "nt":
        raise RuntimeError("本机加密凭据仅支持 Windows；其他平台请设置 DEEPSEEK_API_KEY")
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    dest = Blob()
    api = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(dest)):
        raise RuntimeError("Windows 本机凭据加密/解密失败")
    try:
        return ctypes.string_at(dest.pbData, dest.cbData)
    finally:
        kernel.LocalFree(dest.pbData)


def store_key(key: str, path=STORE):
    if not key.startswith("sk-") or len(key) < 20 or any(c.isspace() for c in key):
        raise ValueError("密钥格式不符合预期")
    data = crypt(key.encode())
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(data)


def read_key(path=STORE):
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key and Path(path).is_file():
        key = crypt(Path(path).read_bytes(), decrypt=True).decode()
    if not key:
        raise RuntimeError("请设置 DEEPSEEK_API_KEY 或运行 credentials.py 保存本机加密密钥")
    return key


def redact(value, key=""):
    text = str(value)
    if key:
        text = text.replace(key, "[REDACTED]")
    return re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[REDACTED]", text)


if __name__ == "__main__":
    try:
        supplied = getpass.getpass("DeepSeek API key (hidden): ") if sys.stdin.isatty() else sys.stdin.readline().strip()
        store_key(supplied)
        print("已保存 Windows 当前用户加密凭据；未保存明文。")
    except Exception as exc:
        print(redact(exc), file=sys.stderr)
        raise SystemExit(1)
