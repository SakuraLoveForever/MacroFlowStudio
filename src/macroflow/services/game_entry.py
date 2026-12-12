"""Read-only entry normalization and preflight for the existing SSJJ login chain."""
from dataclasses import dataclass
import os
from pathlib import Path
import struct


def microclient_executable(root: Path) -> Path:
    return root / 'MicroClient64' / 'MicroClient.exe'


def read_shell_link(path: Path) -> tuple[str, str, str]:
    """Read a link without invoking Resolve, saving it, or executing its target."""
    import pythoncom
    from win32com.shell import shell

    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None,
                                         pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
        link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path), 0)
        return link.GetPath(shell.SLGP_RAWPATH)[0], link.GetArguments(), link.GetWorkingDirectory()
    finally:
        pythoncom.CoUninitialize()


def pe_architecture(path: Path) -> str:
    """Inspect the executable header only; never load the image or its DLLs."""
    with path.open('rb') as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b'MZ':
            raise ValueError('不是有效的Windows PE程序')
        offset = struct.unpack_from('<I', header, 60)[0]
        if offset < 64 or offset > path.stat().st_size - 26:
            raise ValueError('PE头位置无效')
        stream.seek(offset)
        pe = stream.read(26)
        machine, sections, _, _, _, optional_size, flags = struct.unpack_from('<HHIIIHH', pe, 4)
        magic = struct.unpack_from('<H', pe, 24)[0]
        architecture = {0x14c: 'x86', 0x8664: 'x64', 0xaa64: 'ARM64'}.get(machine)
        if (pe[:4] != b'PE\0\0' or not architecture or not sections or not flags & 2
                or flags & 0x2000 or optional_size < 2
                or magic != (0x10b if machine == 0x14c else 0x20b)
                or offset + 24 + optional_size + sections * 40 > path.stat().st_size):
            raise ValueError('PE程序头或架构无效/未支持')
        return architecture


@dataclass(frozen=True)
class EntryCheck:
    title: str
    detail: str
    ok: bool


@dataclass(frozen=True)
class GameEntryResult:
    source: Path
    target: Path | None
    root: Path | None
    component: Path | None
    architecture: str
    arguments: str
    checks: tuple[EntryCheck, ...]

    @property
    def ok(self):
        return bool(self.checks) and all(check.ok for check in self.checks)

    @property
    def error(self):
        return '；'.join(check.detail for check in self.checks if not check.ok)


def inspect_game_entry(source: str | Path, *, running_probe) -> GameEntryResult:
    """Inspect exactly the selected entry, never searching for another installation."""
    original = str(source)
    source = Path(source).expanduser().resolve()
    target = root = component = None
    architecture = arguments = ''
    checks = []
    try:
        if '://' in original:
            raise ValueError('暂不支持URL/Steam入口，请选择现有4399微端的程序、快捷方式或安装目录')
        if source.is_dir():
            root = source
            target = microclient_executable(root)
        else:
            if not source.is_file():
                raise ValueError(f'所选入口不存在：{source}')
            target = source
            if source.suffix.lower() == '.lnk':
                raw, arguments, working = read_shell_link(source)
                if not raw or '://' in raw:
                    raise ValueError('快捷方式没有可支持的程序目标')
                target = Path(os.path.expandvars(raw))
                if not target.is_absolute():
                    target = Path(os.path.expandvars(working) or str(source.parent)) / target
                target = target.resolve()
            if target.suffix.lower() != '.exe':
                raise ValueError('仅支持现有4399微端EXE或指向该程序的快捷方式')
            if target.name.lower() == 'microclient.exe' and target.parent.name.lower() == 'microclient64':
                root = target.parent.parent
            elif target.name.lower() == 'wdlauncher.exe':
                root = target.parent
            else:
                raise ValueError('入口未支持：请选择现有4399微端的WDlauncher.exe或MicroClient64\\MicroClient.exe')
        pe_architecture(target)
        checks.append(EntryCheck('文件与入口', '入口存在且为可识别的PE程序；未执行该程序', True))
        component = microclient_executable(root)
        if not component.is_file():
            raise ValueError(f'缺少现有登录链路需要的组件：{component}')
        architecture = pe_architecture(component)
        checks.append(EntryCheck('微端安装结构', '现有4399直登所需结构有效；不代表已验证游戏登录成功', True))
        checks.append(EntryCheck('组件架构', f'{architecture}（根据PE读取，不根据目录名猜测）', True))
    except Exception as exc:
        checks.append(EntryCheck('入口检查', str(exc), False))
    try:
        running = running_probe()
        checks.append(EntryCheck('进程冲突', '游戏或登录器仍在运行，请关闭后重新检查' if running else '未发现阻止账号切换的游戏进程', not running))
    except Exception as exc:
        checks.append(EntryCheck('进程冲突', f'无法确认游戏运行状态：{exc}', False))
    return GameEntryResult(source, target, root, component, architecture, arguments, tuple(checks))


def save_entry_settings(settings: dict, checked: GameEntryResult, save_settings) -> None:
    """Publish a confirmed result through the existing atomic settings writer."""
    if not checked.ok:
        raise ValueError(checked.error)
    missing = object()
    previous = settings.get('ssjj_game_dir', missing)
    settings['ssjj_game_dir'] = str(checked.root)
    try:
        save_settings()
    except Exception:
        if previous is missing:
            settings.pop('ssjj_game_dir', None)
        else:
            settings['ssjj_game_dir'] = previous
        raise
