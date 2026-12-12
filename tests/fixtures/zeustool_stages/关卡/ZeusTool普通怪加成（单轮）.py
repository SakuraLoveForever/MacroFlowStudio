"""执行 jiacheng 的普通怪加成一轮，不自动重复。"""

from macroflow.script_code import action, press, sequence, wait


def build_script():
    return sequence(
        action('python_script', path='scripts/python/_zeustool_require_pve_battle.py', label='确认已进入对局'),
        press('2', name='2', hold_ms=200),
        press('E', name='E', hold_ms=200),
        press('3', name='3', hold_ms=200),
        press('E', name='E', hold_ms=200),
        press('4', name='4', hold_ms=200),
        press('E', name='E', hold_ms=200),
        press('5', name='5', hold_ms=200),
        press('E', name='E', hold_ms=200),
        press('6', name='6', hold_ms=200),
        press('E', name='E', hold_ms=200),
        press('1', name='1', hold_ms=200),
        press('E', name='E', hold_ms=200),
        press('C', name='C', hold_ms=200),
        action('mouse_button', button='left', down=True, label='左键按下'),
        wait(200, label='左键保持 200 ms'),
        action('mouse_button', button='left', down=False, label='左键松开'),
    )
