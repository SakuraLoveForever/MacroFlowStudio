"""冒险玛雅8的一段定点攻击；运行前先站到原脚本第二个停点。"""

from macroflow.script_code import action, sequence, wait


def build_script():
    # 对应原脚本 27、30–33 行。两处 mi_goto 未合入，站位经过地图 100022 同层校验。
    return sequence(
        action('python_script', path='scripts/python/_zeustool_require_pve_battle.py', label='确认已进入对局'),
        wait(15000, label='原脚本开火前等待'),
        action('ssjj_aim', label='玛雅8定点射击', map_id=100022,
               required_origin=[23478.88, 20473.91, 10362.50],
               fixed_target=[24761.52, 20458.77, 10362.80],
               seconds=2, fire_mode='hold', hold_until_settle=False),
        wait(2000, label='原脚本开火后等待'),
    )
