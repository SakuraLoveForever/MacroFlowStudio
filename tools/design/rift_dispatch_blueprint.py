"""Static review image only; never opens the application or the game."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[2] / 'docs/design/2026-11-07-rift-dispatch'


def render():
    image = Image.new('RGB', (760, 600), '#101722')
    draw = ImageDraw.Draw(image)

    def text(x, y, value, size=14, color='#edf5fc'):
        draw.text((x, y), value, fill=color,
                  font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', size))

    def box(x, y, width, height, color='#192536'):
        draw.rounded_rectangle((x, y, x + width, y + height), radius=6,
                               fill=color, outline='#35485c')

    text(24, 20, '次元裂隙 · 后台自动派遣', 22)
    text(24, 60, '从后面的关卡向前尝试，满足要求即派遣，直到填满全部可用队伍。', 13, '#9fb4c8')
    box(24, 94, 712, 112)
    text(38, 106, '自动派遣规则', 16)
    text(38, 139, '普通关卡：每次 100 次；精英关卡：按可用钥匙数，单队最多 100 次。', 13)
    text(38, 168, '条件不符或次数不足则跳过；完成后自动领取，并立即重新派遣。', 13)
    text(24, 224, '当前队伍', 16)
    text(438, 228, '示例数据 · 队伍数与条件以游戏读取为准', 12, '#9fb4c8')
    box(24, 258, 712, 154)
    columns = (24, 89, 277, 339, 493, 736)
    for x in columns[1:-1]:
        draw.line((x, 258, x, 412), fill='#35485c')
    rows = [('队伍', '关卡', '次数', '预计完成时间', '运行状态'),
            ('1', '后段关卡 · 精英', '24', '11-07 22:45:00', '派遣中 · 剩余 01:12:30'),
            ('2', '后段关卡 · 普通', '100', '11-08 01:30:00', '派遣中 · 剩余 03:57:30'),
            ('3', '自动尝试下一个关卡', '—', '—', '条件不足，继续向前查找')]
    for index, row in enumerate(rows):
        y = 269 + index * 36
        for x, label in zip(columns, row):
            text(x + 9, y, label, 12, '#9fb4c8' if index == 0 else '#edf5fc')
        draw.line((24, y + 27, 736, y + 27), fill='#35485c')
    text(24, 428, '最近记录：11-07 21:32:30  领取成功；已补派普通关卡 100 次。', 13)
    text(24, 458, '保存派遣记录与完成时间；重新打开软件先同步游戏任务，再继续领取和派遣。', 12, '#9fb4c8')
    text(24, 487, '状态：后台运行中 · 已使用 2 / 3 个队伍', 14, '#9bdcf4')
    draw.line((24, 522, 736, 522), fill='#35485c')
    for x, width, label, primary in ((24, 108, '停止自动派遣', True),
                                    (144, 100, '刷新状态', False),
                                    (636, 100, '关闭面板', False)):
        box(x, 546, width, 32, '#2a72c9' if primary else '#192536')
        text(x + 10, 553, label, 13)
    return image


if __name__ == '__main__':
    OUT.mkdir(parents=True, exist_ok=True)
    render().save(OUT / 'dispatch-preview-v1.png')
    print(OUT / 'dispatch-preview-v1.png')
