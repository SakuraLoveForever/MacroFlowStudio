"""泰坦实验室地图 62：原第 2 段已验证路线，到位后清怪。"""

from macroflow.script_code import action, navigate, sequence


def build_script():
    return sequence(
        action('python_script', path='scripts/python/_zeustool_require_pve_battle.py', label='确认已进入对局'),
        navigate(6024.11, 2435.05, 523.88, map_id=62, algorithm='astar',
                 waypoints=[(6489.25, 997.04, 518.16)], attack_at_goal=False,
                 label='泰坦实验室第2段'),
        action('ssjj_aim', map_id=62, required_origin=[6024.11, 2435.05, 523.88],
               fire_mode='hold', use_weapon_skill=True, hold_until_settle=False, clear_ms=2000,
               label='到位后清怪'),
    )
