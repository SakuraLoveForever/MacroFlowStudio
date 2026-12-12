"""Guard row for native ZeusTool-derived action plans; sends no input."""


def main(ctx):
    if not ctx.in_battle():
        raise RuntimeError('请先进入冒险或挑战 PvE 对局，再运行这组战斗动作。')
