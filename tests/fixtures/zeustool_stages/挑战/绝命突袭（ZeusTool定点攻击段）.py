"""绝命突袭的独立定点攻击段：原脚本立足点 (16871.90, 20809.07, 4056.45)。"""

from macroflow.script_code import action, sequence, wait


def build_script():
    return sequence(
        action('python_script', path='scripts/python/_zeustool_require_pve_battle.py', label='确认已进入对局'),
        wait(20000, label='原脚本定点攻击前等待'),
        action('ssjj_aim', label='固定坐标射击', map_id=83,
               fixed_target=[18330.91, 20580.75, 4056.45],
               required_origin=[16871.90, 20809.07, 4056.38],
               seconds=3, fire_mode='hold', hold_until_settle=False),
    )
