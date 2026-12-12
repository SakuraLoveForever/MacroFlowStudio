"""Draw the review proposal without creating or inspecting application windows."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'docs/design/2026-11-07-background-plugins'
FONT = 'C:/Windows/Fonts/msyh.ttc'
BG, PANEL, LINE = '#101722', '#192536', '#35485c'
TEXT, MUTED, ACCENT = '#edf5fc', '#9fb4c8', '#9bdcf4'


def panel(title, subtitle, tabs):
    image = Image.new('RGB', (760, 560), BG)
    draw = ImageDraw.Draw(image)
    def text(x, y, value, size=15, color=TEXT):
        draw.text((x, y), value, font=ImageFont.truetype(FONT, size), fill=color)
    def box(x, y, w, h, label='', selected=False):
        draw.rounded_rectangle((x, y, x+w, y+h), 6,
                               fill='#173b53' if selected else PANEL, outline=LINE)
        if label:
            text(x+12, y+8, label, 14, ACCENT if selected else TEXT)
    text(20, 16, title, 22)
    text(20, 51, subtitle, 13, MUTED)
    for i, label in enumerate(tabs):
        box(20+i*180, 82, 168, 36, label, i == 0)
    draw.line((20, 508, 740, 508), fill=LINE)
    text(20, 522, '蓝图 · 示例数据，不代表真实账号状态', 12, MUTED)
    box(626, 518, 114, 32, '关闭面板')
    return image, draw, text, box


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    pages = []
    im, d, t, b = panel('荣光号 · 工作台与宝箱', '窗口 760 × 560；外边距 20，区块间距 12；选择后自动领取并续造',
                        ['工作台 · 选择配方', '工作台 · 运行状态', '宝箱'])
    t(20, 138, '工作台 1', 17)
    b(20, 172, 720, 40, '已选配方 A（已解锁）                                             ▾')
    t(32, 225, '材料及产出按当前配方显示 · 预计完成 11-07 17:30:00', 14, MUTED)
    t(20, 266, '工作台 2', 17)
    b(20, 300, 720, 40, '已选配方 B（已解锁）                                             ▾')
    t(32, 353, '材料及产出按当前配方显示 · 预计完成 11-07 18:00:00', 14, MUTED)
    b(20, 402, 720, 44, '● 自动运行中；修改选择立即生效，各工作台独立计时', True)
    b(20, 462, 124, 32, '暂停自动制作')
    b(156, 462, 124, 32, '刷新制作状态')
    pages.append(im)

    im, d, t, b = panel('荣光号 · 工作台运行状态', '两个配方分别显示倒计时；领取成功以服务端确认计数',
                        ['工作台 · 运行状态', '工作台 · 选择配方', '宝箱'])
    b(20, 136, 720, 70)
    t(32, 145, '工作台 1 · 配方 A       制作中       剩余 00:12:34', 16)
    t(32, 177, '最近领取：11-07 16:30:00 · 成功 · 累计 6 次', 14, MUTED)
    b(20, 218, 720, 70)
    t(32, 227, '工作台 2 · 配方 B       等待材料       下次重试 00:00:05', 16)
    t(32, 259, '最近领取：11-07 16:00:00 · 成功 · 累计 3 次', 14, MUTED)
    t(20, 308, '领取与制作历史', 17)
    b(20, 344, 720, 144)
    for i, row in enumerate(['时间                 工作台 / 配方       操作       结果',
                             '11-07 16:30:01       1 / 配方 A          续造       已确认',
                             '11-07 16:30:00       1 / 配方 A          领取       成功',
                             '11-07 16:00:02       2 / 配方 B          制作       材料不足']):
        t(32, 354+i*31, row, 14, MUTED if i == 0 else TEXT)
    pages.append(im)

    im, d, t, b = panel('荣光号 · 宝箱', '材料设置与运行状态分开；领取后自动按当前设置继续制作',
                        ['宝箱 · 运行状态', '宝箱 · 材料设置', '工作台'])
    b(20, 136, 720, 100)
    t(32, 146, '● 自动运行中 · 宝箱制作中 · 剩余 00:05:12', 17, ACCENT)
    t(32, 180, '最近领取：11-07 16:20:00 · 成功 · 累计 8 次', 14)
    t(32, 207, '下一次领取：11-07 17:20:00', 14, MUTED)
    t(20, 260, '领取与制作历史', 17)
    b(20, 296, 720, 148)
    for i, row in enumerate(['时间                 操作             结果',
                             '11-07 16:20:01       续造             已确认',
                             '11-07 16:20:00       领取             成功',
                             '11-07 15:20:00       领取             成功']):
        t(32, 307+i*31, row, 14, MUTED if i == 0 else TEXT)
    b(20, 462, 124, 32, '暂停自动制作')
    pages.append(im)

    im, d, t, b = panel('冒险自动进房 · 关卡与次数', '窗口 760 × 560；章节可以批量勾选，展开后可逐关卡选择',
                        ['进房设置', '高级设置', '运行状态'])
    b(20, 134, 100, 32, '全部关卡')
    b(132, 134, 100, 32, '全不选')
    t(460, 143, '剩余挑战次数 / 上限', 14, MUTED)
    b(20, 178, 720, 200)
    rows = ['第 1 章 · 工业区（全部关卡已选）',
            '第 2 章 · 城市突袭（未选）',
            '第 3 章 · 玛雅迷踪（部分关卡已选）',
            '默认全部折叠；点击左侧箭头才展开具体关卡',
            '展开后每行显示：关卡 / 难度，以及剩余次数 / 上限']
    for i, row in enumerate(rows):
        y = 188+i*35
        if i < 3:
            d.polygon([(32, y+4), (32, y+16), (39, y+10)], fill=MUTED)
            d.rectangle((49, y+2, 65, y+18), outline=ACCENT)
            if i == 0:
                d.line([(52, y+10), (56, y+14), (63, y+5)], fill=ACCENT, width=2)
            if i == 2:
                d.rectangle((53, y+8, 61, y+12), fill=ACCENT)
        t(76 if i < 3 else 32, y, row, 15)
    t(20, 394, '房间最长停留', 14)
    b(148, 388, 96, 32, '7  min')
    t(264, 394, '达到时间立即退出当前对局', 14, MUTED)
    t(20, 435, '战力：本次工作流首次读取后保留；后续刷新挑战次数', 14, MUTED)
    t(20, 468, '第一名死亡超过 5 次退出；第一名变化后重新跟踪', 14, MUTED)
    pages.append(im)
    sheet = Image.new('RGB', (1552, 1180), '#090e16')
    for i, page in enumerate(pages):
        sheet.paste(page, (8+(i % 2)*776, 8+(i//2)*588))
        page.save(OUT / f'page-{i+1}.png')
    sheet.save(OUT / 'preview.png')
    im, d, t, b = panel('永恒之境 · 自动后台采集', '选择物品种类即可自动接续；不需要指定页码、采集点或手动点击采集',
                        ['采集设置', '运行状态'])
    t(20, 144, '采集的物品种类', 16)
    b(20, 180, 720, 42, '资质宝石Lv.4.传说')
    d.polygon([(712, 198), (724, 198), (718, 205)], fill=MUTED)
    t(20, 240, '可选示例：超能血清、魔能血清、资质宝石、强化礼包等', 14, MUTED)
    b(20, 282, 720, 128)
    t(32, 294, '自动接续规则', 17)
    t(32, 330, '正在采集：保留当前采集点，继续后台观察', 14)
    t(32, 363, '已完成或被抢：同步服务器状态，选择同类可用采集点', 14)
    b(20, 426, 720, 40, '状态示例：正在采集 · 下次状态同步 00:00:02', True)
    b(20, 474, 124, 28, '暂停自动采集')
    im.save(OUT / 'collection.png')
    im, d, t, b = panel('赛季彩金 · 每周任务后台挂机', '先进入有房间列表的普通频道；自动读取周任务或手动选模式，手动场次默认 3',
                        ['任务与模式', '运行状态'])
    b(20, 130, 720, 36, '任务来源：自动读取赛季彩金每周成就 / 手动选择模式')
    table_font = ImageFont.truetype(FONT, 14)
    d.rounded_rectangle((20, 180, 740, 426), 6, fill=PANEL, outline=LINE)
    for x in (244, 344, 510):
        d.line((x, 180, x, 426), fill=LINE)
    for x, label in ((132, '模式'), (294, '目标场次'), (427, '已确认 / 目标'), (625, '状态')):
        d.text((x, 197), label, font=table_font, fill=MUTED, anchor='mm')
    d.line((20, 214, 740, 214), fill=LINE)
    modes = ['变异联盟', '次元异变', '变异战', '终极变异', '经典团战', '大头英雄', '刀锋战士']
    for i, label in enumerate(modes):
        y = 214+i*30
        center = y+15
        d.rectangle((32, center-8, 48, center+8), outline=ACCENT)
        if i in (0, 4):
            d.line([(35, center), (39, center+4), (46, center-5)], fill=ACCENT, width=2)
        d.text((62, center), label, font=table_font, fill=TEXT, anchor='lm')
        d.rounded_rectangle((260, y+3, 328, y+27), 4, fill=BG, outline=LINE)
        d.text((294, center), '3', font=table_font, fill=TEXT, anchor='mm')
        d.text((427, center), '0 / 3', font=table_font, fill=MUTED, anchor='mm')
        d.text((625, center), '等待执行' if i in (0, 4) else '未勾选', font=table_font, fill=MUTED, anchor='mm')
        if i < 6:
            d.line((20, y+30, 740, y+30), fill=LINE)
    t(20, 435, '运行状态示例：经典团战 · 已战斗 03:12 · 等待本局自然结算', 14, ACCENT)
    t(20, 460, '仅服务器进度增加才计数；满足条件后领取成就，全部完成后停止', 13, MUTED)
    b(20, 482, 112, 26, '开始后台挂机')
    b(144, 482, 92, 26, '停止')
    im.save(OUT / 'season-weekly.png')
    print(OUT / 'preview.png')


if __name__ == '__main__':
    main()
