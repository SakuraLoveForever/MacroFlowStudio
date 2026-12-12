"""Review the chest overflow fix without opening or inspecting the application."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'docs/design/2026-11-07-homeland-chest-fit/preview.png'


def main():
    im = Image.new('RGB', (760, 590), '#0e1621')
    draw = ImageDraw.Draw(im)
    def text(x, y, value, size=13, color='#edf5fc'):
        font = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', size)
        bounds = draw.textbbox((x, y), value, font=font, anchor='lt')
        assert bounds[2] <= 744 and bounds[3] <= 582, (value, bounds)
        draw.text((x, y), value, font=font, fill=color, anchor='lt')
    def box(rect, color='#1a2839', outline='#314256'):
        draw.rounded_rectangle(rect, radius=6, fill=color, outline=outline)
    text(28, 10, '荣光号 · 工作台与宝箱', 12)
    draw.line((739, 10, 748, 19), fill='#edf5fc')
    draw.line((739, 19, 748, 10), fill='#edf5fc')
    text(24, 55, '荣光号后台制作', 21)
    text(45, 101, '工作台', 13, '#9fb4c8')
    text(133, 101, '宝箱', 13, '#9bdcf4')
    draw.line((106, 124, 188, 124), fill='#9bdcf4', width=2)
    box((24, 125, 736, 521))
    box((37, 140, 161, 438), '#14202f')
    box((44, 147, 154, 186), '#123b51', '#123b51')
    draw.line((46, 151, 46, 182), fill='#9bdcf4', width=3)
    text(57, 161, '材料设置', 13)
    text(57, 201, '运行状态', 13, '#9fb4c8')
    text(185, 143, '宝箱材料槽（每槽消耗 1 个，可重复选择）', 13)
    # Each 263px cell: label 39px + gap 8px + selector 216px.
    # The last control ends at x723, inside the actual right page margin.
    for i in range(5):
        x, y = 185 + (i % 2)*275, 175 + (i // 2)*44
        text(x, y+10, f'槽位 {i+1}', 12, '#b2c8dc')
        left, right = x+47, x+263
        assert right <= 723
        box((left, y, right, y+32), '#223247')
        text(left+10, y+9, '宝石 Lv.1', 13)
        draw.polygon([(right-18, y+14), (right-10, y+14), (right-14, y+19)], fill='#9fb4c8')
    text(185, 316, '材料合计 5 个 · 积分 50', 12, '#9fb4c8')
    text(185, 338, '库存待同步；宝石 Lv.1 × 5 / 库存 0', 12, '#9fb4c8')
    text(185, 375, '选择材料后自动开始；后台制造 → 到期领取 → 按已保存槽位继续制造。', 12, '#9fb4c8')
    text(185, 397, '材料不足时等待，绝不替换。', 12, '#9fb4c8')
    box((37, 450, 137, 482), '#1a2839')
    text(48, 460, '暂停自动制作', 12)
    box((149, 450, 224, 482), '#1a2839')
    text(160, 460, '刷新状态', 12)
    text(37, 498, '关闭面板后继续；F12 同时停止工作台和宝箱。', 12, '#9fb4c8')
    box((642, 538, 736, 570), '#1a2839')
    text(660, 549, '关闭面板', 12)
    text(24, 553, '布局蓝图 · 760 × 590 · 示例数据', 11, '#9fb4c8')
    OUT.parent.mkdir(parents=True, exist_ok=True)
    im.save(OUT)
    print(OUT)


if __name__ == '__main__':
    main()
