"""Static sweep-plugin proposal, without creating an application window."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[2] / 'docs/design/2026-11-07-adventure-sweep-all-stages'


def render(status=False):
    image = Image.new('RGB', (760, 560), '#101722')
    draw = ImageDraw.Draw(image)
    def text(x, y, value, size=14, color='#edf5fc'):
        draw.text((x, y), value, fill=color, font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', size))
    def box(x, y, width, height, label='', primary=False):
        draw.rounded_rectangle((x, y, x + width, y + height), radius=6,
            fill='#2a72c9' if primary else '#192536', outline='#35485c')
        if label:
            text(x + 12, y + 8, label.split('▾')[0].rstrip())
            if '▾' in label:
                draw.polygon(((x + width - 22, y + 16), (x + width - 12, y + 16),
                              (x + width - 17, y + 22)), fill='#9fb4c8')
    text(20, 18, '冒险火力扫荡 · 全部关卡', 22)
    text(20, 56, '全部已解锁关卡：勇者试炼每关免费 3 次＋快速 97 次；禁区每关仅免费 3 次。', 13, '#9fb4c8')
    text(40, 94, '扫荡设置', color='#9fb4c8' if status else '#9bdcf4')
    text(158, 94, '运行状态', color='#9bdcf4' if status else '#9fb4c8')
    draw.line((142 if status else 20, 121, 246 if status else 124, 121), fill='#9bdcf4', width=2)
    if status:
        box(20, 138, 720, 58)
        text(32, 149, '冒险会员：已生效 · 本轮已使用 1 天会员卡 × 1', 14)
        text(32, 173, '以下为示例数据，实际次数以游戏同步结果为准。', 12, '#9fb4c8')
        box(20, 210, 720, 182)
        columns = (20, 144, 350, 424, 506, 594, 740)
        for x in columns[1:-1]:
            draw.line((x, 210, x, 392), fill='#35485c')
        rows = [('目标', '关卡 / 难度', '免费', '快速', '合计', '状态'),
                ('勇者试炼', '暴乱监狱 · 噩梦', '3 / 3', '97 / 97', '100 / 100', '已完成'),
                ('勇者试炼', '堕落废墟 · 噩梦', '3 / 3', '17 / 97', '20 / 100', '进行中'),
                ('禁区', '丛林遗迹 · 噩梦', '0 / 3', '不适用', '0 / 3', '等待')]
        for row_index, row in enumerate(rows):
            y = 220 + row_index * 42
            for x, label in zip(columns, row):
                text(x + 10, y, label, 12, '#9fb4c8' if row_index == 0 else '#edf5fc')
            draw.line((20, y + 29, 740, y + 29), fill='#35485c')
        text(20, 407, '最近操作：快速扫荡已确认；完成本关后自动处理下一关。', 13)
    else:
        for y, title in ((138, '勇者试炼'), (252, '禁区')):
            box(20, y, 720, 102)
            draw.rectangle((32, y + 15, 46, y + 29), outline='#9bdcf4')
            draw.line(((35, y + 22), (39, y + 26), (44, y + 18)), fill='#9bdcf4', width=2)
            text(56, y + 10, title, 16)
            text(456, y + 12, '每关 100 · 免费 3 + 快速 97' if title == '勇者试炼'
                 else '每关 3 次 · 仅会员免费扫荡', 13, '#9bdcf4')
            text(32, y + 46, '自动读取并扫荡全部已解锁关卡，无需选择关卡。', 14)
            text(32, y + 74, '优先已解锁的噩梦难度；没有则使用可扫荡的困难 / 普通。', 12, '#9fb4c8')
        text(20, 378, '会员未生效时：自动使用仓库中的“冒险会员卡（1天）” × 1。', 13)
        text(20, 407, '已是会员则直接扫荡；没有 1 天卡或沙漏不足时等待。', 13, '#9fb4c8')
    text(20, 449, '先同步游戏剩余次数；完成后停止，已完成的次数不重复。', 13, '#9fb4c8')
    text(20, 477, '状态：正在后台扫荡…' if status else '状态：点击开始后自动同步全部关卡。', 14)
    box(20, 514, 100, 32, '停止扫荡' if status else '开始扫荡', True)
    box(132, 514, 100, 32, '刷新状态')
    box(640, 514, 100, 32, '关闭面板')
    return image


if __name__ == '__main__':
    OUT.mkdir(parents=True, exist_ok=True)
    for label, status in (('settings', False), ('status', True)):
        render(status).save(OUT / f'{label}-final.png')
    print(OUT)
