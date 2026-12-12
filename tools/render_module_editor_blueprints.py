"""Render source-informed module editor blueprints without importing app UI."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import render_macro_editor_blueprints as base

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'docs/design/module-editors-20261211'
SOURCES = ['src/macroflow/ui/qt/module_editor.py', 'src/macroflow/ui/qt/module_branch_editor.py']


def text(c, x, y, value, width, *, size=12, color='text', bold=False):
    c.text(x, y, value, width, max(20, size + 6), size, color, bold)


def panel(c, x, y, w, h, title):
    c.rect(x, y, w, h, 'card', 'line', 8)
    text(c, x + 16, y + 16, title, w - 32, size=13, bold=True)


def field(c, x, y, w, value, *, disabled=False, dropdown=False, focus=False):
    c.rect(x, y, w, 32, 'bg' if not disabled else 'rail', 'accent' if focus else 'border', 5)
    text(c, x + 10, y + 7, value, w - (34 if dropdown else 20), color='disabled' if disabled else 'text')
    if dropdown:
        points = [(x + w - 20, y + 13), (x + w - 16, y + 17), (x + w - 12, y + 13)]
        c.d.line([(round(a * base.S), round(b * base.S)) for a, b in points], fill=base.C['muted'], width=base.S)
    c.controls.append(dict(label=value, bounds=[x, y, x + w, y + 32]))


def check(c, x, y, value, checked=True, disabled=False):
    c.rect(x, y + 3, 14, 14, 'accent' if checked else 'bg', 'border', 3)
    if checked:
        c.d.line([(round(a * base.S), round(b * base.S)) for a, b in
                  [(x + 3, y + 10), (x + 6, y + 13), (x + 11, y + 6)]], fill=base.C['bg'], width=base.S * 2)
    text(c, x + 23, y + 1, value, 132, color='disabled' if disabled else 'text')


def shell(kind, *, compact=False):
    w, h = (760, 640) if compact else (960, 720)
    c = base.Canvas(w, h)
    c.rect(0, 0, w, 32, 'raised', None, 0)
    text(c, 14, 7, '编辑' + kind + '模块 · 方案预览', w - 70, size=11)
    c.d.line([(round((w - 24) * base.S), 11 * base.S), (round((w - 14) * base.S), 21 * base.S)], fill=base.C['muted'], width=base.S)
    c.d.line([(round((w - 14) * base.S), 11 * base.S), (round((w - 24) * base.S), 21 * base.S)], fill=base.C['muted'], width=base.S)
    text(c, 24, 49, kind + '模块', w - 48, size=19, bold=True)
    subtitle = '识别条件与动作分支分区编辑，参数在一处对齐。' if kind == '动作' else '设置识别规则，预览模板与区域；识别测试不执行动作。'
    text(c, 24, 80, subtitle, w - 48, color='muted', size=11)
    c.rect(24, 112, w - 48, 88, 'card', 'line', 8)
    name_width = 512 if not compact else 340
    text(c, 40, 123, '模块名称', name_width, color='muted', size=11)
    field(c, 40, 146, name_width, '30元奖励叉叉', focus=True)
    x = 568 if not compact else 396
    text(c, x, 123, '作用类型', 200, color='muted', size=11)
    field(c, x, 146, 224 if not compact else 200, '工作流全局' if kind == '动作' else '识别模块', dropdown=True)
    check(c, w - 128, 152, '启用')
    return c


def branches(c, x, y, w, h, *, failure=False):
    panel(c, x, y, w, h, '执行动作')
    c.button(x + 16, y + 50, 100, '成功', 'normal' if failure else 'hover', h=32)
    c.button(x + 124, y + 50, 100, '失败', 'hover' if failure else 'normal', h=32)
    field(c, x + w - 188, y + 50, 172, '简单动作', dropdown=True)
    lx, fx, fw = x + 16, x + 120, w - 136
    text(c, lx, y + 108, '动作', 96)
    field(c, fx, y + 100, fw, '不执行' if failure else '单击', dropdown=True)
    text(c, lx, y + 156, '次数 / 间隔', 96)
    field(c, fx, y + 148, 136, '1 次', disabled=failure)
    field(c, fx + 152, y + 148, fw - 152, '0 ms', disabled=failure)
    text(c, lx, y + 204, '点击位置', 96)
    field(c, fx, y + 196, fw, '识别区域中心', dropdown=True, disabled=failure)
    text(c, lx, y + 252, '自定义坐标', 96, color='disabled')
    field(c, fx, y + 244, fw - 96, '0, 0', disabled=True)
    c.button(x + w - 96, y + 244, 80, '选取', 'disabled', h=32)
    check(c, lx, y + 297, '偏移模式', checked=False)
    field(c, fx, y + 292, fw - 96, '0, 0', disabled=True)
    c.button(x + w - 96, y + 292, 80, '拖动测量', 'disabled', h=32)
    if h >= 380:
        text(c, lx, y + h - 40, '分支切换保持阅读位置；复杂代码段入口仍保留。', w - 32, size=10, color='muted')


def footer(c, *, recognition=False):
    y = c.h - 74
    c.rect(0, y, c.w, 74, 'rail', None, 0)
    c.d.line([(24 * base.S, y * base.S), ((c.w - 24) * base.S, y * base.S)], fill=base.C['line'], width=base.S)
    c.button(24, y + 20, 112, '识别测试', h=34)
    if recognition:
        c.button(144, y + 20, 112, '试测截图', h=34)
        text(c, 272, y + 28, '仅识别，不执行点击', c.w - 540, size=10, color='muted')
    else:
        text(c, 148, y + 28, '测试按识别结果执行成功或失败动作', c.w - 420, size=10, color='muted')
    c.button(c.w - 246, y + 20, 86, '取消', h=34)
    c.button(c.w - 148, y + 20, 124, '保存模块', 'primary', h=34)


def action():
    c = shell('动作')
    panel(c, 24, 216, 400, 184, '识别条件')
    text(c, 40, 264, '关联识别模块', 368, size=11, color='muted')
    field(c, 40, 286, 368, '30元奖励叉叉', dropdown=True)
    c.button(40, 330, 176, '编辑识别', h=32)
    c.button(232, 330, 176, '预览模板', h=32)
    text(c, 40, 374, '切换关联识别后，模块名称自动同步。', 368, size=10, color='muted')
    panel(c, 24, 416, 400, 200, '检测节奏')
    text(c, 40, 468, '进入前等待', 168, size=11, color='muted')
    text(c, 232, 468, '检测间隔', 176, size=11, color='muted')
    field(c, 40, 492, 176, '500 ms')
    field(c, 232, 492, 176, '3000 ms')
    text(c, 40, 540, '多位置点击间隔', 176, size=11, color='muted')
    check(c, 232, 536, '持续操作', checked=False)
    field(c, 40, 568, 176, '100 ms')
    field(c, 232, 568, 176, '3 s', disabled=True)
    branches(c, 440, 216, 496, 400)
    text(c, 24, 626, '工作流全局需加入当前流程；库中启用与运行中检测是不同状态。', 912, size=10, color='warning')
    footer(c)
    return c


def recognition():
    c = shell('识别')
    panel(c, 24, 216, 456, 400, '识别规则')
    for i, name in enumerate(('图像', '文字', '数字', '进程')):
        c.button(40 + i * 108, 266, 100, name, 'hover' if i == 0 else 'normal', h=32)
    text(c, 40, 320, '模板图片', 424, size=11, color='muted')
    field(c, 40, 344, 424, '当前已选模板（18 × 19 px）')
    c.button(40, 388, 136, '选择图片', h=32)
    c.button(184, 388, 136, '截图新建', h=32)
    c.button(328, 388, 136, '预览模板', h=32)
    text(c, 40, 445, '识别区域', 424, size=11, color='muted')
    field(c, 40, 470, 232, '1372, 55, 68, 48')
    c.button(288, 470, 80, '框选', h=32)
    c.button(384, 470, 80, '闪烁区域', h=32)
    text(c, 40, 531, '相似度', 100, size=11, color='muted')
    field(c, 152, 522, 128, '85 %')
    text(c, 296, 531, '图像匹配阈值', 168, size=10, color='muted')
    text(c, 40, 576, '其他识别方式仅显示相关参数，不混排无关字段。', 424, size=10, color='muted')
    panel(c, 496, 216, 440, 400, '模板与区域预览')
    c.rect(512, 266, 408, 180, 'bg', 'line', 5)
    text(c, 556, 320, '模板预览区域', 320, size=16, color='muted')
    text(c, 556, 353, '方案示意，实施时显示实际图片', 320, size=10, color='muted')
    text(c, 512, 470, '尺寸', 80, color='muted')
    text(c, 608, 470, '18 × 19 px', 296)
    text(c, 512, 508, '选区', 80, color='muted')
    text(c, 608, 508, 'X 1372  /  Y 55', 296)
    text(c, 608, 538, 'W 68  /  H 48', 296)
    text(c, 512, 582, '独立测试通过，不代表工作流正在检测。', 408, size=10, color='warning')
    footer(c, recognition=True)
    return c


def compact():
    c = shell('动作', compact=True)
    branches(c, 24, 216, 704, 340, failure=True)
    # Compact state shows the body scrolled to actions; header/footer remain fixed.
    c.rect(738, 216, 4, 340, 'line', None, 2)
    c.rect(738, 416, 4, 106, 'muted', None, 2)
    footer(c)
    return c


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    manifest_path = OUT / 'manifest.json'
    if args.check:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        assert all(digest(OUT / name) == row['sha256'] for name, row in manifest['assets'].items())
        print('Blueprint asset hashes verified; baseline source hashes are provenance, not live GUI evidence')
        return
    OUT.mkdir(parents=True, exist_ok=True)
    assets = {}
    for name, build in [('action-module.png', action), ('recognition-module.png', recognition),
                        ('compact-failure.png', compact)]:
        c = build()
        for entry in c.texts:
            assert all(base.has_glyph(char, entry['size'], entry['bold']) for char in entry['text'])
        for i, first in enumerate(c.texts):
            for second in c.texts[i + 1:]:
                a, b = first['bounds'], second['bounds']
                assert min(a[2], b[2]) <= max(a[0], b[0]) or min(a[3], b[3]) <= max(a[1], b[1]), (
                    'Text overlap', first['text'], second['text'])
        # Text and actual input bounds are already checked at drawing time.
        c.im.save(OUT / name)
        geometry = dict(window=[c.w, c.h], texts=c.texts, controls=c.controls)
        (OUT / (name + '.geometry.json')).write_text(json.dumps(geometry, ensure_ascii=False, indent=2), encoding='utf-8')
        assets[name] = dict(logical_size=[c.w, c.h], sha256=digest(OUT / name),
                            text_count=len(c.texts), control_count=len(c.controls))
    manifest = dict(status='assistant-selected under explicit autonomous authorization; not runtime GUI evidence',
                    sources={name: digest(ROOT / name) for name in SOURCES}, assets=assets)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(assets, ensure_ascii=False))


if __name__ == '__main__':
    main()
