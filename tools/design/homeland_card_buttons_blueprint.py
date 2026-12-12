"""Draw the requested card controls without starting the application."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'docs/design/2026-11-07-homeland-card-buttons'


def draw_card_controls(running):
    image = Image.new('RGB', (932, 320), '#101722')
    draw = ImageDraw.Draw(image)
    def text(x, y, value, size=13, color='#dceafb'):
        draw.text((x, y), value, font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', size),
                  fill=color, anchor='lt')
    def button(x, y, label, primary=False):
        width = 76 if primary else 74 if len(label) == 4 else 54
        draw.rounded_rectangle((x, y, x+width, y+32), radius=7,
                               fill='#2a72c9' if primary else '#192536',
                               outline='#2a72c9' if primary else '#34475d')
        font = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 12)
        draw.text((x+width/2, y+16), label, font=font, fill='#f1f7fc', anchor='mm')
    for top, bottom in ((5, 148), (160, 319)):
        draw.rounded_rectangle((8, top, 931, bottom), radius=8, fill='#192536', outline='#34475d')
    text(21, 16, '奖励一键领取', 14)
    text(21, 37, '仓库礼包、冒险日志、月卡、活跃度与以钛奖励，按勾选内容后台领取。', 12, '#a6bdd2')
    draw.line((9, 60, 931, 60), fill='#34475d')
    text(21, 72, '已选 7 项；已挂接大厅；按当前领取设置后台处理。', 12, '#a6bdd2')
    button(21, 103, '开始领取', True)
    button(105, 103, '领取设置')
    text(21, 173, '荣光号后台制作', 14)
    draw.rounded_rectangle((135, 168, 210, 190), radius=11, fill='#38284d')
    text(141, 174, '∞ 后台常驻', 11, '#d6b4ff')
    draw.line((9, 196, 931, 196), fill='#34475d')
    text(21, 211, '各配方独立计时，完成后自动领取并立即续造' if running else '已停止领取；点击开始领取后按已保存的配方和宝箱材料继续。', 13)
    text(21, 233, '宝箱：探索中，完成后自动领取并按原材料续造' if running else '宝箱：已保存材料，等待开始领取', 13)
    button(21, 255, '停止领取' if running else '开始领取', True)
    button(105, 255, '设置')
    return image


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, running in (('idle', False), ('running', True)):
        draw_card_controls(running).save(OUT / f'{name}.png')
    print(OUT / 'idle.png')


if __name__ == '__main__':
    main()
