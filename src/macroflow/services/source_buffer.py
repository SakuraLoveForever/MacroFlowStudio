"""In-memory Python editing and disk identity, without executing the document."""
from dataclasses import dataclass
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tokenize import detect_encoding


def _decode(raw):
    encoding, _ = detect_encoding(BytesIO(raw).readline)
    newline = '\r\n' if b'\r\n' in raw else '\n' if b'\n' in raw or b'\r' not in raw else '\r'
    return raw.decode(encoding).replace('\r\n', '\n').replace('\r', '\n'), encoding, newline


@dataclass
class PythonSourceBuffer:
    text: str
    encoding: str
    newline: str
    digest: str
    saved_text: str | None = None
    metadata: dict | None = None
    metadata_digest: str | None = None
    saved_metadata: dict | None = None

    @classmethod
    def load(cls, path: Path):
        raw = path.read_bytes()
        text, encoding, newline = _decode(raw)
        return cls(text, encoding, newline, sha256(raw).hexdigest(), text)

    @property
    def dirty(self) -> bool:
        return self.text != self.saved_text or self.metadata != self.saved_metadata

    def needs_write(self, path: Path, raw: bytes) -> bool:
        try:
            current = path.read_bytes()
        except FileNotFoundError:
            current = None
        if current == raw:
            return False
        if current is None or self.digest != sha256(current).hexdigest():
            raise ValueError('源码已在磁盘上变化，请另存为，或重新打开后合并。')
        return True

    def encoded(self) -> bytes:
        raw = self.text.replace('\n', self.newline).encode(self.encoding)
        text, _, _ = _decode(raw)
        if text != self.text:
            raise ValueError('源码的编码声明与实际文件编码不同。')
        return raw

    def mark_saved(self, raw: bytes) -> None:
        self.saved_text, self.encoding, self.newline = _decode(raw)
        self.text = self.saved_text
        self.digest = sha256(raw).hexdigest()

    def to_draft(self) -> dict:
        return dict(text=self.text, encoding=self.encoding, newline=self.newline, digest=self.digest,
                    metadata=deepcopy(self.metadata), metadata_digest=self.metadata_digest)

    @classmethod
    def from_draft(cls, data: dict):
        text, encoding, newline, digest = (data[key] for key in ('text', 'encoding', 'newline', 'digest'))
        if not all(isinstance(v, str) for v in (text, encoding, newline, digest)) or newline not in ('\n', '\r\n', '\r'):
            raise ValueError('脚本源码草稿格式无效。')
        try:
            ''.encode(encoding)
        except LookupError as exc:
            raise ValueError('脚本源码草稿编码无效。') from exc
        return cls(text, encoding, newline, digest, metadata=deepcopy(data.get('metadata')),
                   metadata_digest=data.get('metadata_digest'))
