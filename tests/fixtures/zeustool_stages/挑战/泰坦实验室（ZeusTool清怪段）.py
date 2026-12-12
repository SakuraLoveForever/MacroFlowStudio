"""泰坦实验室的独立清怪阶段；不包含创建房间、寻路、复活或破门。"""

from macroflow.script_code import action, sequence


def build_script():
    return sequence(
        action('python_script', path='scripts/python/_zeustool_require_pve_battle.py', label='确认已进入对局'),
        action('ssjj_aim', fire_mode='hold', use_weapon_skill=True,
               hold_until_settle=False, clear_ms=2000, label='自瞄清怪'),
    )
