"""Windows Credential Manager entries used by the video workbench."""
import ctypes
from ctypes import wintypes


TARGETS = {
    "director": "RedHatWorkbench/OpenAI-Director",
    "toookens": "RedHatWorkbench/Toookens-Assets",
    "elevenlabs": "RedHatWorkbench/ElevenLabs-Skyler",
}
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.c_void_p), ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


_credential_ptr = ctypes.POINTER(_Credential)
_vault = ctypes.WinDLL("advapi32", use_last_error=True)
_vault.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                             ctypes.POINTER(_credential_ptr)]
_vault.CredReadW.restype = wintypes.BOOL
_vault.CredFree.argtypes = [ctypes.c_void_p]
_vault.CredFree.restype = None
_vault.CredWriteW.argtypes = [_credential_ptr, wintypes.DWORD]
_vault.CredWriteW.restype = wintypes.BOOL


def read_key(service):
    target = TARGETS[service]
    record = _credential_ptr()
    if not _vault.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(record)):
        code = ctypes.get_last_error()
        if code == ERROR_NOT_FOUND:
            return ""
        raise ctypes.WinError(code)
    try:
        pointer = record.contents.CredentialBlob
        size = record.contents.CredentialBlobSize
        return ctypes.string_at(pointer, size).decode("utf-16-le") if size else ""
    finally:
        _vault.CredFree(record)


def write_key(service, value):
    target = TARGETS[service]
    value = value.strip()
    if not value or not value.isascii() or any(ord(ch) < 33 or ord(ch) > 126 for ch in value):
        raise ValueError("请输入完整的 API 密钥，检查有无换行或空格。")
    if len(value) * 2 > 2560:
        raise ValueError("密钥超出 Windows 凭据允许的长度。")
    secret = ctypes.create_string_buffer(value.encode("utf-16-le"))
    record = _Credential(Type=CRED_TYPE_GENERIC, TargetName=target,
                         CredentialBlob=ctypes.addressof(secret), CredentialBlobSize=len(secret)-1,
                         Persist=CRED_PERSIST_LOCAL_MACHINE, UserName=service)
    try:
        if not _vault.CredWriteW(ctypes.byref(record), 0):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        ctypes.memset(secret, 0, len(secret))
