"""从共用 jiacheng 脚本迁移的开局操作。"""

from macroflow.script_code import action, press, sequence, wait


def build_script():
    return sequence(
        action('python_script', path='scripts/python/_zeustool_require_pve_battle.py', label='确认已进入对局'),
        press('2', name='2', hold_ms=200, after_delay_ms=50),
        press('V', name='V', hold_ms=200, after_delay_ms=50),
        press('3', name='3', hold_ms=200, after_delay_ms=50),
        press('V', name='V', hold_ms=200, after_delay_ms=50),
        press('4', name='4', hold_ms=200, after_delay_ms=50),
        press('V', name='V', hold_ms=200, after_delay_ms=50),
        press('5', name='5', hold_ms=200, after_delay_ms=50),
        press('V', name='V', hold_ms=200, after_delay_ms=50),
        press('6', name='6', hold_ms=200, after_delay_ms=50),
        press('V', name='V', hold_ms=200, after_delay_ms=50),
        press('1', name='1', hold_ms=200, after_delay_ms=50),
        press('W', name='W', hold_ms=200, after_delay_ms=50),
        press('1', name='1', hold_ms=200, after_delay_ms=50),
        press('1', name='1', hold_ms=200, after_delay_ms=50),
        action('mouse_button', button='left', down=True, label='左键按下'),
        wait(200, label='左键保持 200 ms'),
        action('mouse_button', button='left', down=False, label='左键松开'),
    )
