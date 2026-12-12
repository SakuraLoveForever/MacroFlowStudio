"""Draw secondary-window review blueprints without importing or starting Qt."""
from __future__ import annotations

import ast
import json
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "docs/design/secondary-ui-qfluent-2026-10-30"
FONT_PATH = Path("C:/Windows/Fonts/msyh.ttc")
COLORS = {
    "bg": "#101722", "sidebar": "#141E2C", "surface": "#192536",
    "input": "#202F42", "border": "#2E4054", "text": "#F1F7FC",
    "muted": "#92A9BF", "accent": "#9BDCF4", "selected": "#113A51",
    "primary": "#2A72C9", "disabled": "#637488",
}


class Blueprint:
    def __init__(self, filename: str, width: int, height: int):
        self.filename = filename
        self.image = Image.new("RGB", (width, height), COLORS["bg"])
        self.draw = ImageDraw.Draw(self.image)
        self.width = width
        self.height = height
        self.regions: list[tuple[str, tuple[int, int, int, int]]] = []

    def record(self, name: str, rectangle: tuple[int, int, int, int]):
        left, top, right, bottom = rectangle
        assert 0 <= left < right <= self.width, (name, rectangle)
        assert 0 <= top < bottom <= self.height, (name, rectangle)
        for other_name, other in self.regions:
            overlap = min(right, other[2]) > max(left, other[0]) and min(bottom, other[3]) > max(top, other[1])
            assert not overlap, (self.filename, name, other_name)
        self.regions.append((name, rectangle))

    def rectangle(self, rectangle, fill="surface", radius=6, outline="border"):
        self.draw.rounded_rectangle(rectangle, radius=radius, fill=COLORS[fill],
                                    outline=COLORS[outline] if outline else None)

    def text(self, left, top, value, size=14, color="text", *, record=True):
        font = ImageFont.truetype(str(FONT_PATH), size)
        bounds = self.draw.textbbox((left, top), value, font=font, anchor="lt")
        if record:
            self.record(value, bounds)
        self.draw.text((left, top), value, font=font, fill=COLORS[color], anchor="lt")
        return bounds[2] - bounds[0]

    def field(self, left, top, width, value, *, choice=False, enabled=True, unit=""):
        self.record("字段:" + value, (left, top, left + width, top + 32))
        self.rectangle((left, top, left + width, top + 32))
        color = "text" if enabled else "disabled"
        measured = self.text(left + 10, top + 9, value, 13, color, record=False)
        reserve = 28 if choice else 12
        if unit:
            unit_width = self.text(left + width - 30, top + 10, unit, 12, "muted", record=False)
            reserve = 30 + unit_width
        assert measured + 10 <= width - reserve, (value, width)
        if choice:
            self.draw.line((left + width - 18, top + 13, left + width - 14, top + 17,
                            left + width - 10, top + 13), fill=COLORS[color], width=1)

    def button(self, left, top, width, value, *, primary=False, enabled=True):
        self.record("按钮:" + value, (left, top, left + width, top + 32))
        self.rectangle((left, top, left + width, top + 32), "primary" if primary else "input")
        font = ImageFont.truetype(str(FONT_PATH), 13)
        text_width = self.draw.textlength(value, font=font)
        assert text_width + 16 <= width, value
        self.text(left + (width - text_width) / 2, top + 9, value, 13,
                  "text" if enabled else "disabled", record=False)

    def checkbox(self, left, top, value, *, checked=False):
        font = ImageFont.truetype(str(FONT_PATH), 13)
        width = int(self.draw.textlength(value, font=font)) + 29
        self.record("复选框:" + value, (left, top, left + width, top + 20))
        self.rectangle((left, top, left + 18, top + 18), "selected" if checked else "input", 4)
        if checked:
            self.draw.line((left + 4, top + 9, left + 8, top + 13, left + 14, top + 5),
                           fill=COLORS["accent"], width=2)
        self.text(left + 27, top + 2, value, 13, record=False)

    def line(self, left, top, right):
        self.record("分隔线", (left, top, right, top + 1))
        self.draw.line((left, top, right, top), fill=COLORS["border"])

    def header(self, title, subtitle):
        self.text(24, 22, title, 21)
        self.text(24, 54, subtitle, 13, "muted")

    def navigation(self, items: list[str], selected: str):
        self.rectangle((16, 96, 140, self.height - 88), "sidebar", 8)
        for index, title in enumerate(items):
            top = 112 + index * 44
            self.record("导航:" + title, (24, top, 132, top + 36))
            if title == selected:
                self.rectangle((24, top, 132, top + 36), "selected", 6, outline=None)
                self.draw.rounded_rectangle((24, top + 9, 27, top + 27), radius=1, fill=COLORS["accent"])
            self.text(40, top + 11, title, 13, "text" if title == selected else "muted", record=False)

    def footer(self, accept="确定", cancel="取消", hint="", auxiliary="", enabled=True):
        top = self.height - 72
        self.line(24, top, self.width - 24)
        if hint:
            self.text(24, top + 26, hint, 12, "muted")
        if auxiliary:
            self.button(24, top + 20, 90, auxiliary)
        self.button(self.width - 194, top + 20, 76, cancel)
        self.button(self.width - 106, top + 20, 82, accept, primary=True, enabled=enabled)

    def save(self):
        self.image.save(OUTPUT / self.filename)
        return {"file": self.filename, "size": [self.width, self.height],
                "elements_checked": len(self.regions), "overlaps": 0}


def action_editor():
    canvas = Blueprint("dialog-detail.png", 680, 680)
    canvas.header("编辑动作 · 识图", "识别配置与后续动作分开编辑")
    canvas.navigation(["识别", "成功后", "超时后", "高级"], "识别")
    canvas.checkbox(164, 112, "使用模块引用")
    canvas.field(164, 146, 492, "（未选择模块）", choice=True, enabled=False)
    canvas.text(164, 192, "关闭引用后，使用下方独立识图配置。", 12, "muted")
    canvas.line(164, 222, 656)
    canvas.text(164, 244, "模板图片", 13, "muted")
    canvas.field(164, 268, 266, "未选择图片")
    canvas.button(442, 268, 68, "选择")
    canvas.button(522, 268, 134, "模板区域")
    canvas.text(164, 322, "区域模式", 13, "muted")
    canvas.field(164, 346, 190, "全屏", choice=True)
    canvas.text(164, 400, "搜索区域", 13, "muted")
    canvas.field(164, 424, 300, "留空 = 全屏；x,y,w,h")
    canvas.button(476, 424, 76, "框选")
    canvas.button(564, 424, 92, "显示")
    canvas.checkbox(164, 478, "持续等待（不按超时退出）", checked=True)
    canvas.checkbox(448, 478, "显示识别结果提示", checked=True)
    for left, caption, value, unit, width in (
        (164, "相似度", "85", "%", 100), (290, "检测间隔", "3000", "ms", 144),
        (460, "识别超时", "0", "ms", 144),
    ):
        canvas.text(left, 532, caption, 13, "muted")
        canvas.field(left, 556, width, value, unit=unit)
    canvas.footer(hint="更改仅在确认后保存")
    return canvas.save()


def action_module():
    canvas = Blueprint("overview.png", 640, 620)
    canvas.header("编辑模块 · 动作", "动作绑定到模块；前置识别可以关闭")
    canvas.navigation(["前置识别", "成功动作", "超时动作"], "前置识别")
    canvas.text(164, 112, "名称", 13, "muted")
    canvas.field(164, 136, 452, "跳过结算")
    canvas.checkbox(164, 190, "启用前置识别", checked=True)
    canvas.text(164, 238, "识别模块", 13, "muted")
    canvas.field(164, 262, 348, "结算画面", choice=True)
    canvas.button(524, 262, 92, "编辑识别")
    canvas.line(164, 324, 616)
    canvas.text(164, 348, "时间参数", 15)
    for left, caption, value, width in (
        (164, "开始前", "0", 116), (304, "检测间隔", "3000", 140),
        (468, "识别时限", "5000", 148),
    ):
        canvas.text(left, 390, caption, 13, "muted")
        canvas.field(left, 414, width, value, unit="ms")
    canvas.text(164, 482, "成功和超时动作分别在左侧页面设置。", 13, "muted")
    canvas.text(164, 508, "关闭前置识别后，页面切换为「直接执行动作」。", 12, "muted")
    canvas.footer(accept="保存模块", auxiliary="识别测试")
    return canvas.save()


def simple_form():
    canvas = Blueprint("simple-form.png", 440, 300)
    canvas.header("坐标闪烁定位", "使用屏幕坐标，支持多显示器的负坐标。")
    canvas.text(24, 98, "X 坐标", 13, "muted")
    canvas.field(24, 124, 180, "0")
    canvas.text(236, 98, "Y 坐标", 13, "muted")
    canvas.field(236, 124, 180, "0")
    canvas.text(24, 190, "输入坐标后，点击「闪烁定位」。", 13, "muted")
    canvas.footer(accept="闪烁定位", cancel="关闭")
    return canvas.save()


def recognition_module(mode="image"):
    canvas = Blueprint("recognition-" + mode + ".png", 480, 540)
    canvas.header("编辑模块 · 识别", "识别模块只负责检测，后续操作由动作模块绑定。")
    canvas.text(24, 96, "名称", 13, "muted")
    canvas.field(24, 120, 432, "结算画面" if mode == "image" else "结算文字")
    canvas.text(24, 172, "识别方式", 13, "muted")
    canvas.field(24, 196, 190, "图像识别" if mode == "image" else "文字识别", choice=True)
    if mode == "image":
        canvas.text(24, 248, "模板图片", 13, "muted")
        canvas.field(24, 272, 216, "未选择图片")
        canvas.button(252, 272, 70, "选择")
        canvas.button(334, 272, 122, "截图新建")
        canvas.text(24, 324, "识别区域", 13, "muted")
        canvas.field(24, 348, 240, "留空 = 全屏；x,y,w,h")
        canvas.button(276, 348, 76, "框选")
        canvas.button(364, 348, 92, "显示")
        canvas.text(24, 400, "相似度", 13, "muted")
        canvas.field(24, 424, 100, "85", unit="%")
    else:
        canvas.text(24, 248, "识别区域", 13, "muted")
        canvas.field(24, 272, 240, "留空 = 全屏；x,y,w,h")
        canvas.button(276, 272, 76, "框选")
        canvas.button(364, 272, 92, "显示")
        canvas.text(24, 324, "期望文字", 13, "muted")
        canvas.field(24, 348, 432, "留空表示只要求识别到文字")
        canvas.text(24, 400, "匹配方式", 13, "muted")
        canvas.field(24, 424, 190, "包含", choice=True)
    canvas.footer(accept="保存模块", auxiliary="识别测试")
    return canvas.save()


def list_picker():
    canvas = Blueprint("list-picker.png", 640, 460)
    canvas.header("选择窗口", "选择执行前要激活的窗口；刷新可重新读取当前窗口列表。")
    canvas.rectangle((24, 108, 616, 360), "sidebar", 6)
    canvas.rectangle((25, 109, 615, 149), "surface", 5, outline=None)
    for left, caption in ((38, "窗口标题"), (294, "进程"), (506, "类名")):
        canvas.text(left, 122, caption, 13, "muted")
    canvas.text(72, 220, "当前没有可选窗口", 16)
    canvas.text(72, 256, "打开目标软件后，点击下方「刷新」。", 13, "muted")
    canvas.footer(accept="选择", auxiliary="刷新", enabled=False)
    return canvas.save()


def capture_overlay():
    canvas = Blueprint("capture-overlay.png", 600, 300)
    canvas.rectangle((16, 16, 584, 284), "sidebar", 8)
    canvas.text(32, 34, "框选区域 · 提示层蓝图", 17)
    canvas.text(32, 66, "软件窗口暂时隐藏，在目标屏幕上框选。", 13, "muted")
    canvas.rectangle((56, 108, 544, 204), "selected", 3, outline="accent")
    canvas.text(78, 130, "鼠标拖动选择区域", 15)
    canvas.text(78, 164, "松开确认 · Esc 取消", 13, "muted")
    canvas.text(32, 236, "完成或取消后，恢复发起框选的窗口及其二级窗口。", 13, "muted")
    return canvas.save()


def dialog_inventory():
    entries = []
    for source in sorted((ROOT / "src/macroflow/ui/qt").rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and any(
                isinstance(base, ast.Name) and base.id == "QDialog" for base in node.bases
            ):
                entries.append({"class": node.name, "file": source.relative_to(ROOT).as_posix(),
                                "line": node.lineno})
    return entries


class PreviewImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images: list[dict[str, str | None]] = []

    def handle_starttag(self, tag, attributes):
        if tag == "img":
            self.images.append(dict(attributes))


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    drawings = [action_editor(), action_module(), recognition_module(), recognition_module("text"),
                simple_form(), list_picker(), capture_overlay()]
    parser = PreviewImages()
    parser.feed((OUTPUT / "index.html").read_text(encoding="utf-8"))
    assert {item["src"] for item in parser.images} == {item["file"] for item in drawings}
    for item in parser.images:
        with Image.open(OUTPUT / item["src"]) as preview:
            assert preview.size == (int(item["width"]), int(item["height"]))
            preview.verify()
    inventory = dialog_inventory()
    report = {"renderer": "Pillow; no Qt or application started", "drawings": drawings,
              "html_images_verified": len(parser.images),
              "dialog_classes": inventory, "inline_dialogs": [
                  {"file": "src/macroflow/ui/qt/pages/workflows.py", "purpose": "模块库弹窗"},
              ]}
    (OUTPUT / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"images": len(drawings), "elements_checked": sum(item["elements_checked"] for item in drawings),
                      "overlaps": 0, "dialog_classes": len(inventory)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
