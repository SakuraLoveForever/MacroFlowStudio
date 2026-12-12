"""Static proposal for the shared chapter-priority selector."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[2] / 'docs/design/2026-11-07-adventure-chapter-order'


def render():
    image = Image.new('RGB', (760, 560), '#101722')
    draw = ImageDraw.Draw(image)
    def text(x, y, value, size=13, color='#edf5fc'):
        draw.text((x, y), value, fill=color, font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', size))
    def box(x, y, w, h, label='', primary=False):
        draw.rounded_rectangle((x, y, x+w, y+h), radius=5,
                              fill='#2a72c9' if primary else '#192536', outline='#35485c')
        text(x+10, y+8, label)
    text(16, 12, '冒险自动进房', 16)
    box(14, 48, 124, 444)
    for y, label in ((62,'进房设置'), (104,'高级设置'), (146,'运行状态')):
        if y == 62: box(20,y,112,36,primary=False)
        text(32,y+8,label,14,'#9bdcf4' if y==62 else '#9fb4c8')
    box(162, 48, 584, 444)
    text(178, 60, '进房设置', 16)
    text(178, 88, '执行会先接管游戏大厅；卡死自动重启，登录失效则停止并提示。', 11, '#9fb4c8')
    text(178, 119, '章节优先级', 13)
    box(276, 110, 266, 32, '降序优先（后面的章节先打）')
    draw.polygon(((522,124),(532,124),(527,129)),fill='#9fb4c8')
    text(552, 119, '默认：降序', 12, '#9bdcf4')
    text(178, 151, '可切换为“升序优先”；修改后应用于下一次选房。', 12, '#9fb4c8')
    text(178, 175, '章节默认折叠，勾选章节即选中本章全部关卡。', 12, '#9fb4c8')
    box(178, 201, 550, 152)
    text(190,211,'章节 / 关卡 / 难度',12,'#9fb4c8')
    text(602,211,'剩余挑战次数',12,'#9fb4c8')
    for y, label in ((244,'第 25 章 · 新纪主线'),(278,'第 24 章 · 新纪主线'),(312,'第 23 章 · 新纪主线')):
        draw.polygon(((191,y+6),(191,y+16),(197,y+11)),fill='#9fb4c8')
        draw.rectangle((206,y+5,218,y+17),outline='#9bdcf4')
        draw.line(((208,y+11),(212,y+15),(217,y+7)),fill='#9bdcf4',width=2)
        text(229,y,label,13)
    box(178,362,66,30,'全选')
    box(252,362,76,30,'全不选')
    for y, label, value in ((408,'房间最长停留','7  min'),(440,'队友最高等级至少','60  级')):
        text(178,y,label,13)
        box(358,y-7,110,30,value)
    text(178,477,'队友 VIP 等设置保留在下方，可滚动查看。',11,'#9fb4c8')
    for x,w,label,primary in ((14,104,'开始进房',True),(128,112,'停止（F12）',False),
                              (250,202,'显示/隐藏游戏（F11）',False),(628,118,'关闭窗口',False)):
        box(x,512,w,34,label,primary)
    return image


if __name__ == '__main__':
    OUT.mkdir(parents=True, exist_ok=True)
    render().save(OUT/'chapter-order-v1.png')
