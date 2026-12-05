"""Protect local connection state with Windows user-scoped DPAPI."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_MAX_PLAINTEXT = 4096
_MAX_CIPHERTEXT = 65536


class _DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _transform(data: bytes, function: str, input_limit: int, output_limit: int) -> bytes:
    if os.name != "nt":
        raise NotImplementedError("DPAPI is available only on Windows")
    if not isinstance(data, bytes):
        raise TypeError("DPAPI input must be bytes")
    if len(data) > input_limit:
        raise ValueError("DPAPI input exceeds the size limit")

    crypt32 = ctypes.WinDLL("crypt32.dll", use_last_error=True)
    operation = getattr(crypt32, function)
    blob_pointer = ctypes.POINTER(_DataBlob)
    operation.argtypes = (
        blob_pointer,
        ctypes.c_void_p,  # Optional description, unused in both directions.
        blob_pointer,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        blob_pointer,
    )
    operation.restype = wintypes.BOOL

    kernel32 = ctypes.WinDLL("kernel32.dll")
    local_free = kernel32.LocalFree
    local_free.argtypes = (wintypes.HLOCAL,)
    local_free.restype = wintypes.HLOCAL

    buffer = ctypes.create_string_buffer(data, max(1, len(data)))
    source = _DataBlob(len(data), ctypes.addressof(buffer))
    result = _DataBlob()
    try:
        if not operation(
            ctypes.byref(source),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(result),
        ):
            error = ctypes.get_last_error()
            raise OSError(f"Windows DPAPI {function} failed (error {error})")
        if result.size > output_limit or (result.size and not result.data):
            raise ValueError("Invalid DPAPI output size")
        return ctypes.string_at(result.data, result.size) if result.size else b""
    finally:
        if result.data:
            local_free(result.data)


def protect(data: bytes) -> bytes:
    """Encrypt bytes using DPAPI for the current Windows user."""
    return _transform(data, "CryptProtectData", _MAX_PLAINTEXT, _MAX_CIPHERTEXT)


def unprotect(data: bytes) -> bytes:
    """Decrypt a DPAPI blob for the current Windows user."""
    return _transform(data, "CryptUnprotectData", _MAX_CIPHERTEXT, _MAX_PLAINTEXT)
