"""Share the latest BGR24 frame with a cooperating multiprocessing child.

Create a lock with the same multiprocessing context used to spawn the child.
The owner calls create_shared_frame(capacity, lock) and passes writer.name
and the lock to the child. The child calls open_shared_frame(name, lock).
Both functions return context managers. Keep the owner open until its readers
have closed. This bridge assumes cooperative readers and a single owner.

The little-endian header contains magic, version, sequence, payload capacity,
width, height and row stride in bytes. Payload rows follow the header.
Sequence zero means no frame has been published. Frame.data includes row
padding. To pass a snapshot to find_template_in_image, reshape the uint8
bytes to (height, stride), slice columns to width * 3, then reshape to
(height, width, 3).
"""

from contextlib import contextmanager
from dataclasses import dataclass
from multiprocessing.shared_memory import SharedMemory
from operator import index
from struct import Struct


_MAGIC = b'MFRM'
_VERSION = 1
_HEADER = Struct('<4sIQQIII')
_MAX_DIMENSION = (1 << 32) - 1


@dataclass(frozen=True)
class SharedFrame:
    sequence: int
    width: int
    height: int
    stride: int
    data: bytes


def _payload_size(width: int, height: int, stride: int) -> int:
    if not (0 < width <= _MAX_DIMENSION and 0 < height <= _MAX_DIMENSION
            and width * 3 <= stride <= _MAX_DIMENSION):
        raise ValueError('无效的 BGR24 帧尺寸或行跨度')
    return height * stride


class _Writer:
    def __init__(self, memory, lock, capacity):
        self._memory = memory
        self._lock = lock
        self._capacity = capacity
        self._sequence = 0
        self.name = memory.name

    def publish(self, data: bytes, *, width: int, height: int, stride: int) -> int:
        """Publish one frame and return its sequence number."""
        width, height, stride = index(width), index(height), index(stride)
        size = _payload_size(width, height, stride)
        if size > self._capacity or len(data) != size:
            raise ValueError('BGR24 帧长度与尺寸不符或超过共享区容量')
        with self._lock:
            sequence = self._sequence + 1
            header = _HEADER.pack(_MAGIC, _VERSION, sequence, self._capacity,
                                  width, height, stride)
            self._memory.buf[_HEADER.size:_HEADER.size + size] = data
            self._memory.buf[:_HEADER.size] = header
            self._sequence = sequence
        return sequence


class _Reader:
    def __init__(self, memory, lock):
        self._memory = memory
        self._lock = lock

    def read(self) -> SharedFrame | None:
        """Return a detached snapshot, or None before the first publish."""
        with self._lock:
            if self._memory.size < _HEADER.size:
                raise ValueError('共享区小于帧头长度')
            magic, version, sequence, capacity, width, height, stride = _HEADER.unpack_from(self._memory.buf)
            if (magic, version) != (_MAGIC, _VERSION):
                raise ValueError('共享帧格式或版本不匹配')
            if not 0 < capacity <= self._memory.size - _HEADER.size:
                raise ValueError('共享帧容量超出映射范围')
            if sequence == 0:
                return None
            size = _payload_size(width, height, stride)
            if size > capacity:
                raise ValueError('帧长度超过共享区容量')
            data = bytes(self._memory.buf[_HEADER.size:_HEADER.size + size])
        return SharedFrame(sequence, width, height, stride, data)


@contextmanager
def create_shared_frame(capacity: int, lock):
    """Create a mapping holding up to capacity payload bytes."""
    capacity = index(capacity)
    if capacity <= 0:
        raise ValueError('共享帧容量必须大于零')
    memory = SharedMemory(create=True, size=_HEADER.size + capacity)
    try:
        _HEADER.pack_into(memory.buf, 0, _MAGIC, _VERSION, 0, capacity, 0, 0, 0)
        yield _Writer(memory, lock, capacity)
    finally:
        try:
            memory.unlink()
        finally:
            memory.close()


@contextmanager
def open_shared_frame(name: str, lock):
    """Attach to an owner's mapping using the same process lock."""
    memory = SharedMemory(name=name)
    try:
        yield _Reader(memory, lock)
    finally:
        memory.close()
