"""Render a static gathering-page status proposal without opening the app."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def main():
    output = Path(__file__).resolve().parents[2] / 'docs/design/2026-11-07-forever-land-page/preview.png'
    output.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new('RGB', (760, 560), '#101722')
    draw = ImageDraw.Draw(image)

    def text(x, y, value, size=14, color='#edf5fc'):
        draw.text((x, y), value, fill=color,
                  font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', size))

    text(20, 18, '永恒之境 · 自动后台采集', 22)
    text(20, 58, '冒险 → 战场 → 永恒之境 → 前往采集点', 13, '#9fb4c8')
    text(44, 94, '采集设置')
    text(154, 94, '运行状态', color='#9bdcf4')
    draw.line((136, 122, 240, 122), fill='#9bdcf4', width=2)
    draw.rounded_rectangle((20, 126, 740, 434), radius=6, fill='#192536', outline='#35485c')
    text(32, 140, '最近采集记录（最近 100 条）')
    for x, value in ((44, '时间'), (198, '操作'), (300, '结果')):
        text(x, 178, value, color='#9fb4c8')
    draw.line((32, 207, 728, 207), fill='#35485c')
    text(44, 222, '11-07 18:30:00', 13)
    text(198, 222, '开始采集', 13)
    text(300, 222, '第 12 / 165 页 · 服务器已确认', 13)
    text(20, 450, '正在采集 · 当前采集：第 12 / 165 页', color='#9bdcf4')
    text(20, 476, '完成或被抢后自动同步并续采所选物品', 13)
    for x, width, label in ((20, 124, '暂停自动采集'), (640, 100, '关闭面板')):
        draw.rounded_rectangle((x, 514, x + width, 546), radius=6, fill='#192536', outline='#35485c')
        text(x + 12, 521, label, 13)
    image.save(output)
    print(output)


if __name__ == '__main__':
    main()
