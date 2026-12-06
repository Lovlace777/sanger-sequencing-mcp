"""Windows-current-user encrypted secrets. No plaintext secret files."""
import base64
import ctypes
import json
import os
from pathlib import Path
from ctypes import wintypes

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

STATE = Path(os.environ.get("SEQUENCING_STATE_DIR") or (Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "share"))) / "SequencingMCP"))


class Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def dpapi(data: bytes, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI is required")
    buf = ctypes.create_string_buffer(data)
    src = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    dst = Blob()
    crypt = ctypes.windll.crypt32
    if decrypt:
        ok = crypt.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst))
    else:
        ok = crypt.CryptProtectData(ctypes.byref(src), "Sequencing MCP", None, None, None, 1, ctypes.byref(dst))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(dst.pbData)


def save(name: str, value):
    STATE.mkdir(parents=True, exist_ok=True)
    path = STATE / f"{name}.dpapi"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(dpapi(json.dumps(value, ensure_ascii=False).encode()))
    os.replace(tmp, path)


def load(name: str):
    path = STATE / f"{name}.dpapi"
    return json.loads(dpapi(path.read_bytes(), True)) if path.exists() else None


def init_ingest_key():
    STATE.mkdir(parents=True, exist_ok=True)
    private = STATE / "ingest-key.dpapi"
    if not private.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        private.write_bytes(dpapi(key.private_bytes(serialization.Encoding.PEM,
                                                   serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption())))
    key = serialization.load_pem_private_key(dpapi(private.read_bytes(), True), password=None)
    public = STATE / "ingest-public.pem"
    public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo))
    return public


def import_envelope(path: Path):
    envelope = json.loads(path.read_text())
    key = serialization.load_pem_private_key(dpapi((STATE / "ingest-key.dpapi").read_bytes(), True), password=None)
    aes_key = key.decrypt(base64.b64decode(envelope["key"]),
                          padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    raw = AESGCM(aes_key).decrypt(base64.b64decode(envelope["nonce"]),
                                base64.b64decode(envelope["ciphertext"]), None)
    data = json.loads(raw)
    for provider, session in data.items():
        if provider not in {"bgi", "tsingke"}:
            raise ValueError("Unknown provider")
        save(provider, session)
    return list(data)
