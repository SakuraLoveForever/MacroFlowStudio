"""One read-only account refresh for the current desktop's adventure quotas."""
import time

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_recovery import _windows_for, game_processes
from macroflow.execution.adventure_rooms import RoomPolicy, level_quota_rows, load_catalog
from macroflow.execution.adventure_sweep import AdventureSweepClient
from macroflow.execution.workspace_instance import current_workspace


def query_level_quotas(stopped, *, timeout=15):
    if stopped.is_set():
        raise InterruptedError('关卡查询已取消')
    workspace = current_workspace()
    desktop = workspace.desktop if workspace is not None else None
    processes = game_processes({'airlobbypreloader.exe'})
    windows = _windows_for({process.pid for process in processes}, desktop)
    processes = [process for process in processes if process.pid in windows.values()]
    if not processes:
        raise RuntimeError('当前桌面没有游戏大厅，请先登录游戏大厅再查询')
    if len(processes) > 1:
        raise RuntimeError('当前桌面检测到多个游戏大厅，请只保留要查询的一个')
    process = processes[0]
    identity = process.pid, process.create_time()
    client = AdventureSweepClient(timeout=timeout)
    client.stopped = stopped
    bridge = client.bridge = AdventureBridge(client, require_unity=False)
    try:
        bridge.connect(process.pid, expected_identity=identity)
        deadline = time.monotonic() + timeout
        while bridge.master_socket is None:
            if stopped.is_set():
                raise InterruptedError('关卡查询已取消')
            if time.monotonic() >= deadline:
                raise TimeoutError('游戏大厅账号连接尚未就绪，请稍后重试')
            bridge.probe_master(stopped)
            stopped.wait(.1)
        client.refresh()
        if (not process.is_running() or (process.pid, process.create_time()) != identity
                or process.pid not in _windows_for({process.pid}, desktop).values()):
            raise RuntimeError('游戏大厅已变化，请重新查询剩余关卡')
        return level_quota_rows(RoomPolicy(load_catalog()), client.user)
    finally:
        client.close()
