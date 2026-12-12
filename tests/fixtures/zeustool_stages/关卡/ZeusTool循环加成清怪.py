"""原生清怪，并在选中普通怪时按共享 jiacheng 序列循环加成。"""

from macroflow.script_code import action, sequence


def build_script():
    return sequence(
        action('python_script', path='scripts/python/_zeustool_require_pve_battle.py', label='确认已进入对局'),
        action('ssjj_aim', fire_mode='hold', hold_until_settle=False, clear_ms=2000,
               combo_cooldown_ms=20000, label='原地清怪及普通怪加成',
               normal_combo=[['2', 200], ['E', 200], ['3', 200], ['E', 200],
                             ['4', 200], ['E', 200], ['5', 200], ['E', 200],
                             ['6', 200], ['E', 200], ['1', 200], ['E', 200],
                             ['C', 200], ['left', 200]]),
    )
