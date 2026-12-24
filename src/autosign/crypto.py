import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class StartupError(Exception):
    """可公开的启动失败原因。"""


class Vault:
    def __init__(self, encoded: str):
        try:
            raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
            if len(raw) != 32:
                raise ValueError
        except (ValueError, TypeError, binascii.Error):
            raise StartupError("主密钥缺失或格式错误") from None
        self._cipher = AESGCM(raw)

    @staticmethod
    def context(kind: str, record: str, field: str) -> bytes:
        return f"autosign-next/v1/{kind}/{record}/{field}".encode()

    def seal(self, kind, record, field, text):
        nonce = os.urandom(12)
        return nonce + self._cipher.encrypt(nonce, text.encode(), self.context(kind, record, field))

    def open(self, kind, record, field, data):
        try:
            raw = self._cipher.decrypt(data[:12], data[12:], self.context(kind, record, field))
            return raw.decode()
        except (InvalidTag, ValueError, TypeError, UnicodeError):
            raise StartupError("密钥校验失败或密文损坏") from None
