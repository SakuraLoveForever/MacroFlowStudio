"""Render review-only editor proposals with Pillow; never import application UI.

Run with the project's existing .deps on PYTHONPATH. --check verifies the frozen
assets and owning-source hashes without writing files or opening any window.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/design/macro-editor-20261202"
S = 2
C = dict(bg="#10151D", rail="#141B25", card="#18212D", raised="#202D3D",
         border="#34465C", line="#2B3A4D", text="#EDF4FC", muted="#A8B8CC",
         accent="#8EDCFA", tint="#203C50", success="#91E0BB", warning="#F2D28F",
         danger="#FFABB4", disabled="#8C9BAB")
FONTS = (Path("C:/Windows/Fonts/msyh.ttc"), Path("C:/Windows/Fonts/msyhbd.ttc"))
SOURCES = ["src/macroflow/ui/qt/" + p for p in (
    "app.py", "pages/scripts.py", "pages/workflows.py", "python_source_editor.py",
    "script_editor_window.py", "context.py", "models.py", "script_picker.py",
    "action_editor.py", "workflow_editor.py", "workflow_run_state.py")]
SOURCES += ["src/macroflow/services/session.py", "src/macroflow/workflow_preview.py"]
MAPPING = {
    "script-picker": ("app.py", "_refresh_script_choices"),
    "script-main-source-path": ("pages/scripts.py", "_sync_document_controls"),
    "script-run": ("pages/scripts.py", "run_all"),
    "script-file": ("pages/scripts.py", "__init__"),
    "script-save": ("pages/scripts.py", "save"),
    "source-window": ("script_editor_window.py", "__init__"),
    "source-readonly-dirty": ("python_source_editor.py", "_refresh_controls"),
    "queue-add": ("pages/workflows.py", "_build_queue_add_form"),
    "queue-import": ("pages/workflows.py", "_build_queue_heading"),
    "queue-native-source": ("pages/workflows.py", "_refresh_source_controls"),
    "queue-sections": ("pages/workflows.py", "_build_sections"),
    "queue-globals": ("pages/workflows.py", "_build_globals"),
    "queue-more": ("pages/workflows.py", "_step_toolbar"),
    "queue-context": ("pages/workflows.py", "_step_context_menu"),
    "queue-run-save": ("pages/workflows.py", "_prepare_run"),
    "queue-state": ("pages/workflows.py", "_sync_run_controls"),
    "queue-columns": ("models.py", "WorkflowTableModel"),
    "hotkeys": ("context.py", "_on_hotkey_pressed"),
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def font(size, bold=False):
    return ImageFont.truetype(str(FONTS[bool(bold)]), round(size * S))


@cache
def has_glyph(char, size, bold):
    f = font(size, bold)
    mask, tofu = f.getmask(char), f.getmask(chr(0x10FFFF))
    return char.isspace() or (mask.size, bytes(mask)) != (tofu.size, bytes(tofu))


def verify_geometry(data):
    w,h=data["logical"]
    draw=ImageDraw.Draw(Image.new("RGB",(1,1)))
    for item in data["texts"]:
        x,y,width,height=item["allocation"]
        actual=[v/S for v in draw.textbbox((x*S,y*S),item["text"],font=font(item["size"],item["bold"]),anchor="lt")]
        assert actual==item["bounds"],item
        assert 0<=actual[0]<=actual[2]<=min(w,x+width) and 0<=actual[1]<=actual[3]<=min(h,y+height),item
        assert all(has_glyph(char,item["size"],item["bold"]) for char in item["text"]),item
    for items in (data["texts"],data["controls"]):
        for i,a in enumerate(items):
            aa=a["bounds"]
            assert 0<=aa[0]<=aa[2]<=w and 0<=aa[1]<=aa[3]<=h,a
            for b in items[i+1:]:
                bb=b["bounds"]
                assert not (min(aa[2],bb[2])-max(aa[0],bb[0])>.5 and min(aa[3],bb[3])-max(aa[1],bb[1])>.5),(a,b)
    if "body_start" in data:
        body=data["body_region"]
        for key,start in zip(("texts","controls"),data["body_start"]):
            for item in data[key][start:]:
                a=item["bounds"]
                assert body[0]<=a[0]<=a[2]<=body[2] and body[1]<=a[1]<=a[3]<=body[3],("Body/footer collision",item)


class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.im = Image.new("RGB", (w * S, h * S), C["bg"])
        self.d = ImageDraw.Draw(self.im)
        self.texts, self.controls = [], []

    def rect(self, x, y, w, h, fill="card", border=None, radius=6):
        assert min(x, y, w, h) >= 0 and x+w <= self.w and y+h <= self.h, (x,y,w,h)
        self.d.rounded_rectangle(tuple(round(v*S) for v in (x,y,x+w,y+h)),
                                 radius*S, C.get(fill, fill), C.get(border, border), width=S)

    def text(self, x, y, text, width, height=20, size=12, color="text", bold=False):
        # Real glyph bounds, not len(text) or Latin-only estimates. No elision.
        f = font(size, bold)
        box = self.d.textbbox((x*S, y*S), text, font=f, anchor="lt")
        bounds = [v/S for v in box]
        assert bounds[2] <= x+width and bounds[3] <= y+height, (text, bounds, width, height)
        assert 0 <= bounds[0] <= bounds[2] <= self.w and 0 <= bounds[1] <= bounds[3] <= self.h, text
        self.d.text((x*S, y*S), text, font=f, fill=C[color], anchor="lt")
        self.texts.append(dict(text=text, bounds=bounds, allocation=[x,y,width,height], color=color,size=size,bold=bold))

    def paragraph(self, x, y, text, width, size=12, color="muted", line=23):
        current, yy = "", y
        for char in text:
            if self.d.textlength(current+char, font=font(size)) > width*S:
                self.text(x, yy, current, width, line, size, color)
                current, yy = char, yy+line
            else:
                current += char
        if current:
            self.text(x, yy, current, width, line, size, color)
        return yy+line

    def button(self, x, y, w, text, style="normal", h=30):
        fill = "accent" if style == "primary" else "tint" if style == "hover" else "bg" if style == "pressed" else "card"
        color = "bg" if style == "primary" else "disabled" if style == "disabled" else "danger" if style == "danger" else "text"
        border = "accent" if style == "focus" else "danger" if style == "danger" else "border"
        self.rect(x,y,w,h,fill,border)
        if style == "focus":
            self.rect(x-2,y-2,w+4,h+4,None,"accent",8)
        f = font(12)
        bbox = self.d.textbbox((0,0), text, font=f, anchor="lt")
        tw, th = (bbox[2]-bbox[0])/S, (bbox[3]-bbox[1])/S
        self.text(x+(w-tw)/2,y+(h-th)/2,text,w-8,h-4,12,color)
        self.controls.append(dict(label=text, bounds=[x,y,x+w,y+h]))

    def field(self, x, y, w, value, label=None, disabled=False, numeric=False):
        if label:
            self.text(x,y,label,w,18,11,"muted")
            y += 22
        self.rect(x,y,w,30,"bg","border",5)
        self.text(x+10,y+8,value,w-30,18,12,"disabled" if disabled else "text")
        for dy in ((-4,4) if numeric else (0,)):
            points=[(x+w-17,y+12+dy),(x+w-13,y+16+dy),(x+w-9,y+12+dy)]
            if numeric and dy==-4:
                points=[(x+w-17,y+12),(x+w-13,y+8),(x+w-9,y+12)]
            self.d.line([(round(a*S),round(b*S)) for a,b in points],fill=C["muted"],width=S)
        self.controls.append(dict(label=label or value,bounds=[x,y,x+w,y+30]))

    def check(self, x, y, label, width):
        self.rect(x,y,14,14,"accent",radius=3)
        self.d.line([(round((x+3)*S),round((y+7)*S)),(round((x+6)*S),round((y+10)*S)),
                     (round((x+11)*S),round((y+4)*S))],fill=C["bg"],width=2*S)
        if label:
            self.text(x+22,y,label,width-22,20,12)
        self.controls.append(dict(label=label or "启用：已勾选",bounds=[x,y,x+width,y+16]))

    def scroll(self, x, y, h):
        self.rect(x,y,3,h,"line",radius=1)
        self.rect(x,y+2,3,min(h-4,48),"muted",radius=1)

    def save(self, name):
        # Parent surfaces contain children; text and control peers must not collide.
        data=dict(name=name,logical=[self.w,self.h],pixels=list(self.im.size),
                  texts=self.texts,controls=self.controls,glyph_and_control_overlap=0,
                  elided_or_clipped_text=0,missing_glyphs=0)
        if hasattr(self,"body_start"):
            data.update(body_start=self.body_start,body_region=self.body_region)
        verify_geometry(data)
        self.im.save(OUT/name)
        data["sha256"]=digest(OUT/name)
        return data


def shell(w,h,route):
    c=Canvas(w,h)
    wide=w>=1100
    rail=176 if wide else 64 if w>=720 else 48
    head=48 if wide else 40
    foot=64 if wide else 52
    c.rect(0,0,w,head,"rail",radius=0)
    c.text(16,14 if wide else 12,"MACRO",100,22,15 if wide else 12,"accent",True)
    c.text(rail+24 if wide else 126,16 if wide else 13,route+" · 待确认蓝图",260,20,12)
    c.button(w-222,8 if wide else 5,122,"命令 Ctrl+K",h=32 if wide else 30)
    c.button(w-88,8 if wide else 5,72,"设置",h=32 if wide else 30)
    c.rect(0,head,rail,h-head,"rail",radius=0)
    items=["工作台","多任务","脚本","模块","插件","管理"]
    for i,label in enumerate(items):
        yy=head+12+i*(28 if h<400 else 42)
        if label==route:
            c.rect(4,yy,rail-8,27 if h<400 else 34,"tint")
            c.rect(4,yy+5,3,18,"accent",radius=1)
        c.text(24 if wide else 9 if rail==64 else 5,yy+8,label,rail-30 if wide else rail-10,18,12 if wide else 10,"accent" if label==route else "muted")
    c.text(24 if wide else 9 if rail==64 else 5,h-30,"日志",rail-30 if wide else rail-10,18,11,"muted")
    c.rect(rail,h-foot,w-rail,foot,"rail",radius=0)
    c.text(rail+16,h-foot+20,"就绪",100,18,12,"success",True)
    if wide:
        c.text(rail+92,h-foot+21,"当前任务未运行",300,18,11,"muted")
    bx=w-318
    c.button(bx,h-foot+(16 if wide else 11),98,"运行","primary")
    c.button(bx+110,h-foot+(16 if wide else 11),76,"暂停","disabled")
    c.button(bx+198,h-foot+(16 if wide else 11),104,"停止 F12","disabled")
    x=rail+(24 if wide else 16 if w>=720 else 12)
    c.body_start=[len(c.texts),len(c.controls)]
    c.body_region=[x,head,w,h-foot]
    return c,x,w-x-(24 if wide else 16 if w>=720 else 12),head,foot


def document_bar(c,x,y,aw,name,script=True):
    c.text(x,y+7,name,aw-250,20,15,bold=True)
    c.button(x+aw-238,y,68,"文件")
    c.button(x+aw-160,y,68,"保存")
    c.button(x+aw-82,y,82,"刷新" if script else "导入队列")


def script_page(w,h):
    c,x,aw,head,foot=shell(w,h,"脚本")
    wide=w>=1100
    y=head+16
    document_bar(c,x,y,aw,"初始化.py")
    y+=44
    # Type/chapter/document stay together; chapter never disappears by category.
    cw=146 if wide else 108 if w>=720 else 88
    c.field(x,y,cw,"原生脚本")
    c.field(x+cw+8,y,cw,"章节：—",disabled=True)
    c.field(x+cw*2+16,y,aw-cw*2-16,"初始化.py")
    y+=46
    if h<400:
        c.text(x,y,"原生脚本 · 未保存",aw,20,12,"warning",True)
        c.button(x,y+30,180,"打开源码编辑窗","primary")
        c.button(x+192,y+30,100,"脚本属性")
        c.text(x,y+72,"次数、录制与检测选项在下方；正文可滚动。",aw-12,18,11,"muted")
        c.scroll(w-7,head+8,h-head-foot-16)
    else:
        left=round(aw*.64) if wide else aw
        panel_h=292 if wide else 136
        c.rect(x,y,left,panel_h,"card","line")
        c.text(x+16,y+17,"脚本文档",left-32,24,16,bold=True)
        c.text(x+16,y+52,"原生脚本 · 未保存",left-32,20,12,"warning")
        c.text(x+16,y+81,"scripts / 原生 / 初始化.py",left-32,20,12,"muted")
        c.button(x+16,y+110 if wide else y+104,180,"打开源码编辑窗","primary")
        c.button(x+208,y+110 if wide else y+104,100,"脚本属性")
        if wide:
            c.paragraph(x+16,y+170,"主页面管理文档与执行。源码在独立窗口中查找、编辑和保存，共用当前会话。",left-32)
            c.text(x+16,y+242,"只读查看不会自动进入编辑模式。",left-32,20,11,"muted")
        opts=x+left+20 if wide else x
        oy=y if wide else y+panel_h+16
        ow=aw-left-20 if wide else aw
        if wide:
            c.text(opts,oy+8,"执行选项",ow,22,15,bold=True)
            oy+=48
        c.text(opts,oy+8,"次数",42,18,12,"muted")
        c.field(opts+48,oy,88,"1",numeric=True)
        if wide:
            c.check(opts,oy+54,"运行前激活目标窗口",ow)
            c.check(opts,oy+90,"启用全局模块",ow)
            c.button(opts,oy+130,160,"开始 / 结束录制")
            c.button(opts+172,oy+130,100,"单步执行")
            c.text(opts,oy+185,"录制模式与动作运行保留原入口。",ow,20,11,"muted")
            c.button(opts,oy+225,100,"脚本设置")
            c.button(opts+112,oy+225,100,"动作运行")
        else:
            c.check(opts+152,oy+9,"激活目标窗口",228)
            c.check(opts+388,oy+9,"全局模块",aw-388)
            c.button(opts,oy+42,160,"开始 / 结束录制")
            c.button(opts+172,oy+42,100,"单步执行")
            c.text(opts+288,oy+51,"F 键保留原业务语义",aw-288,20,11,"muted")
            c.button(opts,oy+84,100,"脚本设置")
            c.button(opts+112,oy+84,100,"动作运行")
        if wide:
            yy=y+panel_h+28
            c.text(x,yy,"文档与运行边界",aw,24,16,bold=True)
            c.paragraph(x,yy+36,"打开另一脚本时保留原有保存 / 放弃 / 取消确认。切页不重建源码窗，不清空文本选择、撤销栈或未保存会话。",aw-20)
            c.text(x,yy+104,"摸金路线 / 编号与到点任务：仅匹配脚本显示原入口。",aw,20,12,"muted")
            c.text(x,yy+144,"布局候选：内容示例，不是实际文件、运行状态或性能结果。",aw,20,11,"muted")
    return c.save(f"script-{w}x{h}.png")


def workflow_table(c,x,y,aw,rows,wide=False):
    # Compact view preserves every column through a real horizontal-scroll proposal.
    widths=[28,58,aw-404,45,58,44,42,64,65] if wide else [28,52,aw-278,44,54,42,58]
    labels=["#","类型","名称","次数","间隔","启用","运行","超时","状态"] if wide else ["#","类型","名称","次数","启用","运行","状态"]
    assert min(widths)>0
    c.rect(x,y,aw,28+len(rows)*36,"card","line")
    c.rect(x+1,y+1,aw-2,27,"raised",radius=0)
    xx=x
    for label,width in zip(labels,widths):
        c.text(xx+6,y+8,label,width-8,18,10,"muted")
        xx+=width
    for i,name in enumerate(rows):
        yy=y+28+i*36
        if i==0:
            c.rect(x+2,yy+1,aw-4,34,"tint",radius=3)
            c.rect(x+2,yy+6,3,22,"accent",radius=1)
        values=[str(i+1),"脚本",name,"1","0 ms","是","执行","不限时","未执行"] if wide else [str(i+1),"脚本",name,"1","是","执行","未执行"]
        xx=x
        for label,value,width in zip(labels,values,widths):
            if label=="启用":
                c.check(xx+10,yy+10,"",14)
            elif label=="运行":
                c.button(xx+2,yy+7,width-4,"执行",h=23)
            else:
                c.text(xx+6,yy+11,value,width-8,20,10,"accent" if i==0 else "text")
            xx+=width
    if not wide:
        # Interval/timeout remain right of this viewport, not removed from model.
        by=y+28+len(rows)*36
        c.rect(x,by,aw,10,"bg",radius=0)
        c.rect(x+2,by+3,aw-30,4,"line",radius=1)
        c.rect(x+2,by+3,round((aw-30)*.78),4,"muted",radius=1)
        c.text(x+aw-18,by-2,">",14,14,11,"muted")
        if len(rows)==1:
            c.scroll(x+aw-5,y+29,len(rows)*36-2)


def add_form(c,x,y,aw,wide):
    c.text(x,y,"添加任务",aw,22,15,bold=True)
    gap=12 if wide else 8
    unit=(aw-gap*4)/5
    vals=[("任务类型","脚本"),("分类","原生"),("章节","—"),("关卡","—"),("次数","1")]
    for i,(label,val) in enumerate(vals):
        c.field(x+i*(unit+gap),y+34,unit,val,label,
                disabled=label in ("章节","关卡"),numeric=label=="次数")
    c.text(x,y+100,"版本",48,18,11,"muted")
    c.field(x+48,y+92,aw-274,"初始化.py")
    c.button(x+aw-214,y+92,126,"设置并加入")
    c.button(x+aw-76,y+92,76,"加入","primary")


def workflow_page(w,h):
    c,x,aw,head,foot=shell(w,h,"多任务")
    wide=w>=1100
    y=head+16
    document_bar(c,x,y,aw,"示例工作流",False)
    y+=44
    if h<400:
        c.text(x+114,y-36,"原生 · 未保存",130,18,11,"warning")
        c.button(x,y,98,"步骤 (3)","hover")
        c.button(x+110,y,126,"全局模块 (1)")
        c.button(x+aw-192,y,80,"更多")
        c.button(x+aw-100,y,100,"编辑选中")
        workflow_table(c,x,y+40,aw,["初始化.py"])
        c.text(x,y+116,"下滚添加任务；间隔 / 超时列横向滚动。",aw-10,20,11,"muted")
        c.scroll(w-7,head+8,h-head-foot-16)
    else:
        c.text(x,y+4,"原生队列 · 未保存",aw-346,20,12,"warning")
        c.button(x+aw-334,y-3,100,"全局选项")
        c.button(x+aw-222,y-3,100,"编辑选中")
        c.button(x+aw-110,y-3,110,"清空列表","danger")
        y+=44
        c.button(x,y,98,"步骤 (3)","hover")
        c.button(x+110,y,126,"全局模块 (1)")
        c.button(x+aw-80,y,80,"更多")
        rows=["初始化.py","循环任务.py","结束清理.py"]
        workflow_table(c,x,y+42,aw,rows,wide)
        yy=y+42+28+len(rows)*36+12
        if wide:
            c.text(x,yy,"选中 1 行 · 未执行",aw,20,11,"accent")
            c.text(x,yy+34,"选中不等于正在执行；启用复选框与运行状态分别表达。",aw,20,12,"muted")
            add_form(c,x,yy+80,aw,True)
            c.text(x,yy+244,"来源为 Python 工作流时：步骤仅静态只读预览；从文件菜单进入记事本。",aw,20,12,"muted")
            c.text(x,yy+276,"运行 / 分段 / 仅此步骤沿用既有准备、保存与检测选项。",aw,20,11,"muted")
        else:
            c.text(x,yy,"选中 1 行；间隔 / 超时列横向滚动查看。",aw,20,11,"muted")
            c.text(x,yy+32,"添加任务（类型 / 分类 / 章节 / 关卡 / 次数 / 版本）",aw,20,12,bold=True)
            c.text(x,yy+58,"设置并加入、加入位于下方。正文可滚动。",aw,20,11,"muted")
            c.scroll(w-7,head+8,h-head-foot-16)
    return c.save(f"workflow-{w}x{h}.png")


def states():
    c=Canvas(1280,900)
    c.text(32,24,"编辑与执行 · 状态蓝图",1216,34,24,bold=True)
    c.text(32,70,"候选规则；示例文案不代表真实文件、运行结果或已实现的新反馈。",1216,22,13,"muted")
    # Focus on real source/native differences rather than imaginary rich editors.
    for x,title,lines in [
        (32,"脚本：文档概览 → 独立源码窗",["主页面不恢复隐藏动作表为默认视图。","原生脚本：可解析动作与源码共享同一会话。","逻辑源码：不保证可解析动作；不伪造动作表。","源码窗初始只读；编辑 / 查找 / 保存沿用原窗口。"]),
        (656,"多任务：原生队列 ≠ Python 源码",["原生：步骤 / 全局模块、启用、重排与参数可编辑。","Python：静态只读预览，不执行 builder 来填表。","源码预览为空也不等同于工作流不可运行。","只读时保存、加任务、重排与全局选项禁用。"])]:
        c.rect(x,112,592,174,"card","line")
        c.text(x+16,128,title,560,24,16,bold=True)
        for i,line in enumerate(lines):
            c.text(x+16,168+i*26,line,560,20,12,"muted")
    stages=[("未保存","保留草稿；保存失败保留错误与原文。","warning"),
            ("运行中 / 已暂停","禁用冲突修改；暂停按钮切换为继续。","accent"),
            ("恢复中 / 停止中","保留原任务标识；收尾结束前禁用再次启动。","warning"),
            ("已完成 / 已停止 / 失败","失败保留原文；原生工作流可重试失败步骤。","danger")]
    for i,(title,body,col) in enumerate(stages):
        x=32+(i%2)*624; y=310+(i//2)*92
        if i==3:
            c.text(x,y,"已完成",120,24,16,"success",True)
            c.text(x+124,y,"已停止",120,24,16,"muted",True)
            c.text(x+248,y,"执行失败",180,24,16,"danger",True)
        else:
            c.text(x,y,title,592,24,16,col,True)
        c.text(x,y+36,body,592,20,12,"muted")
    c.text(32,514,"空 / 加载 / 错误",1216,24,16,bold=True)
    c.text(32,550,"空：保留文件与导入入口，运行按真实可执行性禁用。加载：保留旧列表，刷新变为取消。",1216,22,12,"muted")
    c.text(32,580,"读取或语法错误：展示实际位置 / 原文，不清空文档，不用固定百分比冒充进度。",1216,22,12,"muted")
    for i,(label,style) in enumerate([("默认","normal"),("悬停","hover"),("按下","pressed"),("键盘焦点","focus"),("禁用","disabled"),("保存","primary")]):
        c.button(32+i*166,630,150,label,style,34)
    c.text(32,704,"键盘语义保持；不把底栏运行标成 F9 / F10",1216,24,16,bold=True)
    c.text(32,742,"F8：运行时暂停 / 继续；否则先坐标记录，再录制。F9：当前脚本。F10：当前工作流。F12：紧急停止。",1216,22,12,"muted")
    c.text(32,780,"小窗：固定执行栏外的正文滚动；表格可横滚。字体放大时换行 / 重排，不把文本缩小到不可读。",1216,22,12,"muted")
    c.text(32,818,"切页保持选择、滚动、编辑草稿是待实现验收目标；当前模型 reset 仍可能清空选择。",1216,22,12,"muted")
    c.text(32,858,"未覆盖：源码独立窗、步骤 / 属性 / 触发条件 / 插件参数 / 文件对话框的新布局；保留原窗口。",1216,22,11,"muted")
    return c.save("states-1280x900.png")


def source_map():
    files={}
    for rel in SOURCES:
        p=ROOT/rel
        raw=p.read_bytes()
        tree=ast.parse(raw.decode("utf-8-sig"))
        symbols=[dict(name=n.name,line=n.lineno,end=n.end_lineno) for n in ast.walk(tree)
                 if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))]
        literals=[dict(line=n.lineno,call=ast.unparse(n.func),text=[a.value for a in n.args if isinstance(a,ast.Constant) and isinstance(a.value,str)])
                  for n in ast.walk(tree) if isinstance(n,ast.Call) and any(isinstance(a,ast.Constant) and isinstance(a.value,str) for a in n.args)
                  and any(s in ast.unparse(n.func) for s in ("button","Action","QLabel","CheckBox","addItem","setText"))]
        files[rel]=dict(sha256=hashlib.sha256(raw).hexdigest(),symbols=symbols,controls=literals)
    routes={}
    for key,(file,symbol) in MAPPING.items():
        rel="src/macroflow/ui/qt/"+file
        matches=[s for s in files[rel]["symbols"] if s["name"]==symbol]
        assert matches,(key,symbol)
        routes[key]=dict(file=rel,symbol=symbol,locations=matches)
    return dict(kind="static owning-source snapshot, not runtime coverage",files=files,mapping=routes)


def contrast():
    def luminance(h):
        rgb=[int(h[i:i+2],16)/255 for i in (1,3,5)]
        linear=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in rgb]
        return sum(a*b for a,b in zip(linear,(.2126,.7152,.0722)))
    ratios={}
    # These are supported foreground/background uses, not a promise that every
    # token can be placed on every other token (disabled/tint is only 4.05:1).
    for fg in ("text","muted","disabled","accent","success","warning","danger"):
        for bg in ("bg","rail","card") + (("raised","tint") if fg!="disabled" else ("raised",)):
            a,b=sorted([luminance(C[fg]),luminance(C[bg])])
            ratios[fg+"/"+bg]=round((b+.05)/(a+.05),3)
    a,b=sorted([luminance(C["bg"]),luminance(C["accent"])])
    ratios["bg/accent"]=round((b+.05)/(a+.05),3)
    assert min(ratios.values())>=4.5
    return ratios


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check",action="store_true")
    args=parser.parse_args()
    if args.check:
        evidence=json.loads((OUT/"asset-checks.json").read_text(encoding="utf-8"))
        snapshot=json.loads((OUT/"source-map.json").read_text(encoding="utf-8"))
        assert evidence["generator_sha256"]==digest(Path(__file__)),"Generator changed; rerender required"
        for f in evidence["font_files"]:
            assert digest(Path(f["path"]))==f["sha256"],"Font changed"
        for rel,data in snapshot["files"].items():
            assert digest(ROOT/rel)==data["sha256"], "Owning source changed: "+rel
        for data in evidence["images"]:
            p=OUT/data["name"]
            assert digest(p)==data["sha256"],p
            with Image.open(p) as im:
                im.load()
                assert list(im.size)==data["pixels"],p
            assert data["glyph_and_control_overlap"]==0 and data["elided_or_clipped_text"]==0
            verify_geometry(data)
        assert evidence["contrast"]==contrast()
        print(f"CHECK OK: {len(evidence['images'])} PNG; {len(snapshot['files'])} owning hashes; min text contrast {min(contrast().values())}:1")
        return
    OUT.mkdir(parents=True,exist_ok=True)
    images=[]
    for w,h in ((820,480),(1280,800),(600,312)):
        images.extend((script_page(w,h),workflow_page(w,h)))
    images.append(states())
    sheet=Canvas(1280,1080)
    sheet.text(24,16,"脚本 / 多任务 · 推荐结构总览",1232,32,22,bold=True)
    sheet.text(24,58,"设计蓝图，不是运行截图；三档桌面客户区 + 状态契约；等待用户阅图确认。",1232,22,12,"muted")
    positions=[(24,106,600,352),(656,106,600,352),(24,494,600,375),(656,494,600,375)]
    names=["script-820x480.png","workflow-820x480.png","script-1280x800.png","workflow-1280x800.png"]
    for (x,y,w,h),name in zip(positions,names):
        sheet.text(x,y,name,w,20,12,"accent")
        with Image.open(OUT/name) as im:
            preview=im.resize((w*S,h*S),Image.Resampling.LANCZOS)
            sheet.im.paste(preview,(x*S,(y+26)*S))
    sheet.text(24,918,"最小 600×312：脚本保留源码入口，多任务保留步骤表；正文滚动，不用执行栏遮盖内容。",1232,24,13)
    sheet.text(24,960,"所有布局与状态仅为候选；独立源码窗及既有业务弹窗保持原布局，本轮不实施产品代码。",1232,24,13,"muted")
    sheet.text(24,1002,"完整 600×312 图与状态板请查看同目录；此总览缩略图不用于字号 / DPI 验收。",1232,24,12,"muted")
    images.append(sheet.save("contact-sheet.png"))
    (OUT/"source-map.json").write_text(json.dumps(source_map(),ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    evidence=dict(kind="Pillow proposal asset checks only; no QApplication/QWidget or application execution",
                  scale=S,font_files=[dict(path=str(p),sha256=digest(p)) for p in FONTS],
                  generator_sha256=digest(Path(__file__)),images=images,contrast=contrast())
    (OUT/"asset-checks.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"RENDER OK: {len(images)} PNG; no text elision/clipping/peer overlap; min text contrast {min(contrast().values())}:1")


if __name__=="__main__":
    main()
