"""Shared autoroute setup and concise execution on the single-IO runtime."""
from copy import deepcopy

_MAP_FIELDS = ('waypoints', 'custom_route', 'route')


def create_room_and_run(ctx, path, *, channel, mode, difficulty, password, camp=None):
    """Let the parent reuse an active battle, or create and load the requested room."""
    options = {}
    if channel == 'adventure':
        from .ssjj_room_catalog import adventure_difficulty_selection

        difficulty, multiple_id = adventure_difficulty_selection(mode, difficulty)
        options['multiple_id'] = multiple_id
        if camp is not None:
            options['camp'] = camp
    room = dict(channel=channel, mode=mode, difficulty=difficulty, room_password=password, **options)
    return ctx.run_native_autoroute(path, room=room)


def press(runtime, key, hold_ms=200):
    code = ord(key) if isinstance(key, str) else key
    runtime.key_down(code)
    runtime.sleep(hold_ms)
    runtime.key_up(code)
    runtime.sleep(50)


def boost_actions(keys, key_interval_ms):
    """每个按键只触发一次；相邻按键之间插入独立、非阻塞等待。"""
    keys = ''.join(keys.split())
    actions = []
    for index, key in enumerate(keys):
        actions.append((key, 0))
        if index + 1 < len(keys):
            actions.append((None, key_interval_ms))
    return actions


def _wait_for_spawn_pose(runtime):
    runtime.sleep(94)
    for _ in range(150):
        runtime.checkpoint()
        x, y, _z = runtime.position()
        if x != 0 or y != 0:
            return
        runtime.sleep(100)
    raise TimeoutError('等待地图角色坐标就绪超时')


def _enable_combat_and_boost(
    runtime,
    *,
    backpack,
    boost_keys,
    boost_key_interval_ms,
    boost_loop_interval_seconds,
    boost_cooldown_driven=None,
    enemy_distance=18000,
    clear_wait=2,
):
    runtime.select_backpack(backpack)
    runtime.key_seq_cooldown(20000)
    runtime.boss_key_seq_cooldown(20000)
    runtime.key_seq_clear()
    runtime.boss_key_seq_clear()
    runtime.set_auto_attack(False)
    runtime.set_auto_fire(False)
    runtime.show_aim(False)
    runtime.start()
    runtime.set_enemy_dist(enemy_distance)
    runtime.show_aim(True)
    runtime.set_enemy_clear_wait(clear_wait)
    if boost_cooldown_driven is None:
        runtime.configure_boost(boost_keys, boost_key_interval_ms, boost_loop_interval_seconds)
    else:
        runtime.configure_boost(
            boost_keys, boost_key_interval_ms, boost_loop_interval_seconds,
            cooldown_driven=boost_cooldown_driven,
        )
    while not runtime.boost_ready():
        runtime.sleep(20)
    runtime.set_auto_attack(True)
    runtime.set_auto_fire(True)


def prepare_adventure(runtime, *, backpack, boost_keys,
                      boost_key_interval_ms, boost_loop_interval_seconds):
    """Apply the common equipment bonuses and combat sequence through runtime IO."""
    _wait_for_spawn_pose(runtime)
    _enable_combat_and_boost(
        runtime,
        backpack=backpack,
        boost_keys=boost_keys,
        boost_key_interval_ms=boost_key_interval_ms,
        boost_loop_interval_seconds=boost_loop_interval_seconds,
    )
    # 兼容既有首轮前冲动作序列。
    for key in '1w11':
        press(runtime, key)
    runtime.mouse_down(0)
    runtime.sleep(200)
    runtime.mouse_up(0)


def _resolved_navigation_action(navigation, *, use_custom_navigation: bool, map_id: int | None):
    from .ssjj_navigation_slots import ROUTE_SLOT_1

    action = deepcopy(navigation or {})
    if use_custom_navigation:
        return action
    cleaned = {
        key: value for key, value in action.items()
        if key not in _MAP_FIELDS and not key.startswith('numbered_')
    }
    cleaned.update(
        map_id=map_id if map_id is not None else cleaned.get('map_id'),
        target=[],
        node_target=None,
        network_nodes=[],
        network_edges=[],
        red_doors=[],
        route_slot=ROUTE_SLOT_1,
    )
    return cleaned


def run_autoroute(
    runtime,
    *,
    backpack=3,
    boost_keys='3e',
    boost_key_interval_ms=200,
    boost_loop_interval_seconds=20,
    boost_cooldown_driven=True,
    red_door_no_mob_delay_seconds=None,
    navigation=None,
    use_custom_navigation=True,
    map_id=None,
    enemy_distance=18000,
    clear_wait=2,
):
    """Unified concise entry: auto-target, auto-fire, CD-driven boost, shortest-path route & red doors."""
    _wait_for_spawn_pose(runtime)
    _enable_combat_and_boost(
        runtime,
        backpack=backpack,
        boost_keys=boost_keys,
        boost_key_interval_ms=boost_key_interval_ms,
        boost_loop_interval_seconds=boost_loop_interval_seconds,
        boost_cooldown_driven=boost_cooldown_driven,
        enemy_distance=enemy_distance,
        clear_wait=clear_wait,
    )
    action = _resolved_navigation_action(
        navigation,
        use_custom_navigation=bool(use_custom_navigation),
        map_id=map_id,
    )
    if red_door_no_mob_delay_seconds is not None:
        action['red_door_no_mob_delay_seconds'] = float(red_door_no_mob_delay_seconds)
    try:
        return runtime.navigate(action)
    finally:
        runtime.shutdown()


def navigate(runtime, action):
    """使用当前战斗与后台IO通道，消费小地图编辑器保存的完整导航参数。"""
    # 在脚本线程等待；控制器仍逐帧检测敌人并处理后台IO。
    runtime.sleep(action.get('delay_ms', 0))
    result = runtime.navigate(action)
    runtime.shutdown()
    return result


def follow_route(runtime, points, *, roles=None):
    """Follow every flagged point and keep fighting until the round settles."""
    runtime.path_clear()
    if roles is not None and (len(roles) != len(points) or any(role not in ('walk', 'gate', 'finish') for role in roles)):
        raise ValueError('每个原始路点都需要明确的 walk/gate/finish 角色。')
    for index, point in enumerate(points):
        runtime.path_add(*point, *(() if roles is None else (roles[index],)))
    runtime.path_start()
    while runtime.is_running():
        runtime.checkpoint()
        runtime.sleep(100)
    runtime.shutdown()
