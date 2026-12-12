"""Bounded read-only AIR object access for the fingerprinted lobby runtime.

No injection, target function calls or process-memory mutation. Discovery runs
once on the caller's worker; subsequent observations follow validated pointers.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from hashlib import sha256
from pathlib import Path
import struct
import time

import psutil


class AirMemoryError(RuntimeError):
    pass


class _Region(ctypes.Structure):
    _fields_ = [('base', ctypes.c_uint64), ('allocation', ctypes.c_uint64),
                ('allocation_protect', wintypes.DWORD), ('pad', wintypes.DWORD),
                ('size', ctypes.c_uint64), ('state', wintypes.DWORD),
                ('protect', wintypes.DWORD), ('kind', wintypes.DWORD), ('pad2', wintypes.DWORD)]


class _Module(ctypes.Structure):
    _fields_ = [('dwSize', wintypes.DWORD), ('module_id', wintypes.DWORD),
                ('pid', wintypes.DWORD), ('global_uses', wintypes.DWORD), ('process_uses', wintypes.DWORD),
                ('base', ctypes.c_void_p), ('size', wintypes.DWORD), ('handle', wintypes.HANDLE),
                ('name', wintypes.WCHAR * 256), ('path', wintypes.WCHAR * 260)]


class ReadOnlyAirProcess:
    def __init__(self, pid, *, stopped=lambda: False):
        self.process = psutil.Process(int(pid))
        if self.process.name().casefold() != 'airlobbypreloader.exe':
            raise AirMemoryError('目标不是生死狙击 AIR 大厅')
        self.identity = self.process.pid, self.process.create_time()
        self.stopped = stopped
        self.handle = None
        self.kernel = k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
        k.ReadProcessMemory.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(_Region), ctypes.c_size_t]
        k.VirtualQueryEx.restype = ctypes.c_size_t
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.GetExitCodeProcess.restype = wintypes.BOOL
        self.handle = k.OpenProcess(0x1000 | 0x10, False, self.identity[0])
        if not self.handle:
            raise AirMemoryError(f'无法只读打开大厅进程（Windows {ctypes.get_last_error()}）')
        try:
            self.check()
            self.air = self._runtime_module()
        except BaseException:
            self.close()
            raise

    def _runtime_module(self):
        k = self.kernel
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.Module32FirstW.argtypes = k.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Module)]
        k.Module32FirstW.restype = k.Module32NextW.restype = wintypes.BOOL
        snapshot = k.CreateToolhelp32Snapshot(0x08 | 0x10, self.identity[0])
        if snapshot in (None, ctypes.c_void_p(-1).value):
            raise AirMemoryError('无法枚举大厅的 AIR 运行库')
        try:
            row = _Module()
            row.dwSize = ctypes.sizeof(row)
            ok = k.Module32FirstW(snapshot, ctypes.byref(row))
            while ok:
                if row.name.casefold() == 'adobe air.dll':
                    return {'base': int(row.base), 'size': int(row.size), 'path': Path(row.path)}
                ok = k.Module32NextW(snapshot, ctypes.byref(row))
        finally:
            k.CloseHandle(snapshot)
        raise AirMemoryError('未找到已载入的 Adobe AIR.dll')

    def check(self):
        if self.stopped():
            raise InterruptedError('页面操作已取消')
        status = wintypes.DWORD()
        if not self.handle or not self.kernel.GetExitCodeProcess(self.handle, ctypes.byref(status)) or status.value != 259:
            raise AirMemoryError('原大厅进程已退出或只读句柄失效')
        if self.process.create_time() != self.identity[1]:
            raise AirMemoryError('原大厅进程身份已变化')

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def read(self, address, size):
        if not self.handle or not 0x10000 <= int(address) < 0x80000000 or not 0 < size <= 20_000_000:
            raise AirMemoryError('页面内存读取范围无效')
        if self.stopped():
            raise InterruptedError('页面读取已取消')
        buffer, count = ctypes.create_string_buffer(size), ctypes.c_size_t()
        if not self.kernel.ReadProcessMemory(self.handle, address, buffer, size, ctypes.byref(count)) or count.value != size:
            raise AirMemoryError('页面对象已失效或无法完整读取')
        return buffer.raw

    def u32(self, address):
        return struct.unpack('<I', self.read(address, 4))[0]

    def u16(self, address):
        return struct.unpack('<H', self.read(address, 2))[0]

    def native_pointer(self, address):
        return self.air['base'] <= address < self.air['base'] + self.air['size']

    def find(self, patterns):
        """One bounded discovery pass, not a periodic observer or UI-thread call."""
        self.check()
        deadline, address, scanned = time.monotonic() + 20, 0, 0
        found = {key: [] for key in patterns}
        if not patterns or any(not value or len(value) > 128 for value in patterns.values()):
            raise ValueError('无效的页面寻址模式')
        while address < 0x80000000:
            if self.stopped():
                raise InterruptedError('页面寻址已取消')
            if time.monotonic() > deadline:
                raise AirMemoryError('页面初次寻址超时；没有切换到屏幕或前台输入')
            row = _Region()
            if not self.kernel.VirtualQueryEx(self.handle, address, ctypes.byref(row), ctypes.sizeof(row)):
                break
            end = row.base + row.size
            if end <= address:
                raise AirMemoryError('页面内存区域布局无效')
            if (row.state == 0x1000 and row.kind == 0x20000
                    and row.protect & 0xff in (4, 8, 0x40, 0x80) and not row.protect & 0x100):
                for part in range(row.base, min(end, 0x80000000), 1024 * 1024):
                    if self.stopped() or time.monotonic() > deadline:
                        raise AirMemoryError('页面寻址取消或超时')
                    size = min(1024 * 1024 + 128, end - part)
                    scanned += size
                    if scanned > 900 * 1024 * 1024:
                        raise AirMemoryError('页面初次寻址超出读取预算')
                    try:
                        data = self.read(part, size)
                    except AirMemoryError:
                        continue  # A concurrently released region is not a match.
                    for key, pattern in patterns.items():
                        start = 0
                        while (offset := data.find(pattern, start)) >= 0:
                            hit = part + offset
                            if hit not in found[key]:
                                found[key].append(hit)
                            if len(found[key]) > 1000:
                                raise AirMemoryError('页面寻址命中过多，拒绝猜测')
                            start = offset + 1
            address = end
        self.check()
        return found


def slot_layout(rows, *, start, total):
    """Observed ia32 AVM slot packing: 32-bit scalars, pointers, aligned doubles."""
    if start < 16 or start % 4 or total < start or total > 65536:
        raise ValueError('页面字段布局范围无效')
    primitives = {'int', 'uint', 'Boolean'}
    narrow = start
    pointer = narrow + sum(kind in primitives for _, kind in rows) * 4
    wide = (pointer + sum(kind not in primitives | {'Number'} for _, kind in rows) * 4 + 7) & ~7
    result = {}
    for name, kind in rows:
        if name in result or kind in {'float', 'float4'}:
            raise ValueError('重复字段或未验证的字段类型')
        if kind in primitives:
            offset, narrow = narrow, narrow + 4
        elif kind == 'Number':
            offset, wide = wide, wide + 8
        else:
            offset, pointer = pointer, pointer + 4
        if offset + (8 if kind == 'Number' else 4) > total:
            raise ValueError('页面字段超出当前类型大小')
        result[name] = (kind, offset)
    return result


class AirObjects:
    """Named slots of the exact loaded ABC; no arbitrary ActionScript execution."""
    def __init__(self, memory, profile, main, popup):
        self.m, self.profile, self.main, self.popup = memory, profile, main, popup
        self.pool = memory.u32(self.traits(main) + 60)
        self.abc = memory.u32(self.pool + 112) - 4
        self.layouts = {}

    def string(self, obj):
        if not obj:
            return None
        if not self.m.native_pointer(self.m.u32(obj)):
            raise AirMemoryError('页面字符串不是当前 AIR 对象')
        buffer, master, length, flags = struct.unpack('<IIII', self.m.read(obj + 8, 16))
        if length > 300:
            raise AirMemoryError('页面文字超过读取预算')
        if flags & 6 == 4:
            if not self.m.native_pointer(self.m.u32(master)) or self.m.u32(master + 20) & 6 == 4:
                raise AirMemoryError('页面依赖字符串的主对象无效')
            buffer += self.m.u32(master + 8)
        if not length:
            return ''
        return self.m.read(buffer, length * (2 if flags & 1 else 1)).decode('utf-16-le' if flags & 1 else 'latin1')

    def traits(self, obj):
        if not obj or obj % 8 or not self.m.native_pointer(self.m.u32(obj)):
            raise AirMemoryError('页面对象的原生类型无效')
        traits = self.m.u32(self.m.u32(obj + 8) + 20)
        if not self.m.native_pointer(self.m.u32(traits)):
            raise AirMemoryError('页面类型元数据无效')
        return traits

    def type_name(self, obj):
        return self.string(self.m.u32(self.traits(obj) + 72)) if obj else None

    def layout(self, traits, depth=0):
        if depth > 48:
            raise AirMemoryError('页面类型继承链异常')
        if traits in self.layouts:
            return self.layouts[traits]
        if self.m.u32(traits + 60) != self.pool:
            return {}  # Native builtins have no lobby ABC slots to decode.
        parent = self.m.u32(traits + 8)
        result = dict(self.layout(parent, depth + 1)) if parent else {}
        position = self.m.u32(traits + 88) - self.abc
        description = self.profile['classes'].get(str(position))
        if description is None or self.string(self.m.u32(traits + 72)) != description['native_name']:
            raise AirMemoryError('当前页面类型与已核验的客户端指纹不符')
        start = self.m.u16(traits + 118)
        if not start and parent:
            start = self.m.u32(parent + 120) or self.m.u32(parent + 124)
        result.update(slot_layout(description['slots'], start=start, total=self.m.u32(traits + 124)))
        self.layouts[traits] = result
        return result

    def field(self, obj, name):
        try:
            kind, offset = self.layout(self.traits(obj))[name]
        except KeyError:
            raise AirMemoryError(f'当前页面缺少已核验字段：{name}') from None
        raw = self.m.u32(obj + offset)
        if kind == 'String':
            return self.string(raw)
        if kind == 'Number':
            return struct.unpack('<d', self.m.read(obj + offset, 8))[0]
        if kind == 'int':
            return struct.unpack('<i', struct.pack('<I', raw))[0]
        if kind == 'Boolean' and raw not in (0, 1):
            raise AirMemoryError('页面布尔状态尚不一致')
        return raw

    def object_field(self, obj, name):
        try:
            kind, offset = self.layout(self.traits(obj))[name]
        except KeyError:
            raise AirMemoryError(f'当前页面缺少已核验对象字段：{name}') from None
        raw = self.m.u32(obj + offset)
        if kind in ('Object', '*'):
            if raw in (0, 4, 12):
                return 0
            if raw & 7 != 1:
                raise AirMemoryError('页面字段不是对象引用')
            raw &= ~7
        if raw:
            self.traits(raw)
        return raw

    def object_vector(self, obj):
        if not (self.type_name(obj) or '').startswith('Vector.<'):
            raise AirMemoryError('页面集合不是对象向量')
        data = self.m.u32(obj + 24)
        length = self.m.u32(data + 4)
        return self._elements(data, length, limit=1000)

    def object_array(self, obj):
        if self.type_name(obj) != 'Array':
            raise AirMemoryError('弹窗集合不是数组')
        data, start, used, length = struct.unpack('<IIII', self.m.read(obj + 16, 16))
        if start != 0 or used != length or self.m.u32(data + 4) != length:
            raise AirMemoryError('弹窗栈正在切换或为未验证的稀疏数组')
        return self._elements(data, length, limit=100)

    def _elements(self, data, length, *, limit):
        if length > limit:
            raise AirMemoryError('页面集合超过读取预算')
        if not length:
            return []
        atoms = struct.unpack('<' + 'I' * length, self.m.read(data + 8, length * 4))
        if any(atom & 7 != 1 for atom in atoms) or self.m.u32(data + 4) != length:
            raise AirMemoryError('页面集合已变化或包含非对象元素')
        return [atom & ~7 for atom in atoms]


def discover(memory, profile):
    """Find roots afresh; never persist process addresses across sessions."""
    if sha256(memory.air['path'].read_bytes()).hexdigest() != profile['air_sha256']:
        raise AirMemoryError('Adobe AIR 版本尚未核验，页面导航已禁用')
    pack = lambda value: struct.pack('<I', value)
    buffers = [value + 1 for value in memory.find({'name': b'\x0cMainMediator'})['name']]
    refs = memory.find({str(value): pack(value) for value in buffers}) if buffers else {}
    strings = []
    for values in refs.values():
        for address in values:
            candidate = address - 8
            try:
                if (candidate % 8 == 0 and memory.native_pointer(memory.u32(candidate))
                        and memory.u32(candidate + 16) == 12 and memory.u32(candidate + 20) & 0x11 == 0x10):
                    strings.append(candidate)
            except AirMemoryError:
                continue
    refs = memory.find({str(value): pack(value) for value in set(strings)}) if strings else {}
    traits = []
    for values in refs.values():
        for address in values:
            candidate = address - 72
            try:
                if candidate % 8 or not memory.native_pointer(memory.u32(candidate)):
                    continue
                pool = memory.u32(candidate + 60)
                abc = memory.u32(pool + 112) - 4
                if memory.u32(candidate + 88) - abc == profile['main_position']:
                    code = memory.u32(pool + 108)
                    buffer, length = memory.u32(code + 4), memory.u32(code + 8)
                    if buffer != abc or length != profile['abc_length']:
                        continue
                    if sha256(memory.read(abc, length)).hexdigest() == profile['abc_sha256']:
                        traits.append(candidate)
            except AirMemoryError:
                continue
    if len(set(traits)) != 1:
        raise AirMemoryError('不能唯一确认当前大厅的页面类型或客户端指纹')
    main_traits = traits[0]
    pool = memory.u32(main_traits + 60)
    classes = memory.u32(pool + 128)
    if memory.u32(classes + 4) != profile['class_count']:
        raise AirMemoryError('当前大厅类注册表已变化')
    popup_traits = memory.u32(classes + 8 + profile['popup_index'] * 4)
    targets = {'main': main_traits, 'popup': popup_traits}
    refs = memory.find({key: pack(value) for key, value in targets.items()})
    tables = {}
    for key, addresses in refs.items():
        for address in addresses:
            candidate = address - 20
            try:
                if candidate % 8 == 0 and memory.native_pointer(memory.u32(candidate)):
                    tables[f'{key}:{candidate}'] = candidate
            except AirMemoryError:
                continue
    refs = memory.find({key: pack(value) for key, value in tables.items()}) if tables else {}
    roots = {'main': set(), 'popup': set()}
    for key, addresses in refs.items():
        kind = key.split(':')[0]
        for address in addresses:
            candidate = address - 8
            try:
                if candidate % 8 or not memory.native_pointer(memory.u32(candidate)) or memory.u32(candidate + 4) & 0x0fffffff > 1_000_000:
                    continue
                objects = AirObjects(memory, profile, candidate if kind == 'main' else next(iter(roots['main']), candidate), candidate)
                if kind == 'main' and objects.type_name(candidate) == 'MainMediator' and objects.string(memory.u32(candidate + 28)) == 'MainMediator':
                    roots['main'].add(candidate)
                elif kind == 'popup' and objects.type_name(candidate) == 'PopupManager$' and memory.native_pointer(memory.u32(candidate + 20)):
                    objects.traits(memory.u32(candidate + 16))
                    roots['popup'].add(candidate)
            except (AirMemoryError, ValueError, UnicodeError):
                continue
    if any(len(values) != 1 for values in roots.values()):
        raise AirMemoryError('无法唯一确认当前大厅页面根与弹窗根，拒绝使用旧地址')
    memory.check()
    return next(iter(roots['main'])), next(iter(roots['popup']))
