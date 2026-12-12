from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import json

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'docs/design/macro-console-20261202'
S=2
C=dict(bg='#10151D',rail='#141B25',card='#18212D',raised='#202D3D',border='#34465C',line='#2B3A4D',text='#EDF4FC',muted='#A8B8CC',accent='#8EDCFA',tint='#203C50',success='#91E0BB',warning='#F2D28F',danger='#FFABB4',disabled='#8C9BAB')
REG='C:/Windows/Fonts/msyh.ttc'; BOLD='C:/Windows/Fonts/msyhbd.ttc'
def font(n=12,b=False): return ImageFont.truetype(BOLD if b else REG,round(n*S))
class Canvas:
 def __init__(self,w,h): self.w=w;self.h=h;self.im=Image.new('RGB',(w*S,h*S),C['bg']);self.d=ImageDraw.Draw(self.im)
 def box(self,x,y,w,h,fill='card',outline=None,r=8):
  fill=C.get(fill,fill);outline=C.get(outline,outline)
  self.d.rounded_rectangle(tuple(round(v*S) for v in (x,y,x+w,y+h)),r*S,fill,outline,width=S)
 def line(self,x,y,x2,y2,c='line',width=1):self.d.line(tuple(round(v*S) for v in (x,y,x2,y2)),fill=C.get(c,c),width=width*S)
 def text(self,x,y,t,n=12,c='text',b=False):self.d.text((x*S,y*S),t,font=font(n,b),fill=C.get(c,c),stroke_width=0)
 def fit(self,x,y,t,maxw,n=12,c='text',b=False):
  while self.d.textlength(t,font=font(n,b))>maxw*S:t=t[:-2]+'…'
  self.text(x,y,t,n,c,b)
 def btn(self,x,y,w,t,style='normal',h=30,n=12):
  fill='accent' if style=='primary' else 'tint' if style=='hover' else 'bg' if style=='pressed' else 'card'
  border='accent' if style=='focus' else 'danger' if style=='danger' else 'border'
  tc='bg' if style=='primary' else 'disabled' if style=='disabled' else 'danger' if style=='danger' else 'text'
  self.box(x,y,w,h,fill,border,r=6)
  tw=self.d.textlength(t,font=font(n)) / S
  self.text(x+(w-tw)/2,y+(h-n)/2-2,t,n,tc)
  if style=='focus':self.box(x-3,y-3,w+6,h+6,fill=None,outline='accent',r=8)
 def field(self,x,y,w,t,h=30,select=False):
  self.box(x,y,w,h,'bg','accent' if select else 'border',r=5);self.fit(x+10,y+6,t,w-33,12);self.line(x+w-17,y+12,x+w-13,y+16,'muted');self.line(x+w-13,y+16,x+w-9,y+12,'muted')
 def card(self,x,y,w,h,title,meta=''):
  self.box(x,y,w,h,'card','line');self.text(x+16,y+13,title,13,b=True)
  if meta:self.fit(x+w-155,y+14,meta,139,11,'muted')
 def save(self,n):self.im.save(OUT/n)

def shell(w,h,route='工作台',phase='就绪'):
 c=Canvas(w,h);wide=w>=1100;rail=176 if wide else 64 if w>=720 else 48;head=48 if wide else 40;foot=64 if wide else 52
 c.box(0,0,w,head,'rail',r=0);c.line(0,head,w,head)
 c.text(16,12 if wide else 9,'MACRO',16 if wide else 13,'accent',True)
 c.text(rail+24 if w>=720 else 112,14 if wide else 10,route if wide else route+' · 蓝图',14 if wide else 12,b=True)
 if wide:c.text(rail+100,16,'设计蓝图 · 非运行截图',11,'muted')
 cw=200 if wide else 122
 c.btn(w-cw-104,8 if wide else 6,cw,'搜索命令   Ctrl+K' if wide else '命令 Ctrl+K',h=32 if wide else 28,n=12 if wide else 10)
 c.btn(w-92,8 if wide else 6,76,'设置',h=32 if wide else 28,n=12 if wide else 11)
 c.box(0,head,rail,h-head,'rail',r=0);c.line(rail,head,rail,h)
 items=['工作台','多任务','脚本','动作模块','插件','管理']
 for i,t in enumerate(items):
  yy=head+20+i*(32 if h<400 else 44 if wide else 42)
  if t==route:c.box(8 if wide else 4,yy-4,rail-16 if wide else rail-8,28 if h<400 else 36,'tint',r=6);c.box(8 if wide else 4,yy+4,3,20,'accent',r=1)
  if wide:c.text(24,yy+4,f'{i+1:02}',10,'accent' if t==route else 'muted');c.text(54,yy+2,t,13,'accent' if t==route else 'muted')
  else:c.text(9 if rail==64 else 5,yy+4,t if len(t)<=3 else '模块',11 if rail==64 else 10,'accent' if t==route else 'muted')
 if h<450:
  c.line(8,h-48,rail-8,h-48);c.text(5,h-31,'日志',10,'muted')
 if h>=450:
  c.line(12,h-foot-64,rail-12,h-foot-64);c.text(22 if wide else 10,h-foot-46,'运行日志' if wide else '日志',12 if wide else 11,'muted')
 c.box(rail,h-foot,w-rail,foot,'rail',r=0);c.line(rail,h-foot,w,h-foot)
 c.box(rail+16,h-foot+20,7,7,'success' if phase=='就绪' else 'accent',r=3);c.text(rail+31,h-foot+14,phase,12,b=True)
 if wide:c.text(rail+31,h-foot+35,'执行状态来自任务事件',10,'muted')
 bx=w-(336 if wide else 292);by=h-foot+(16 if wide else 11)
 c.btn(bx,by,104 if wide else 92,'运行','primary' if route=='多任务' else 'disabled',h=32 if wide else 30)
 c.btn(bx+(116 if wide else 100),by,80 if wide else 72,'暂停','disabled',h=32 if wide else 30)
 c.btn(bx+(208 if wide else 180),by,112 if wide else 96,'停止  F12','disabled',h=32 if wide else 30)
 return c,rail,head,foot

def workbench(w,h):
 c,r,head,foot=shell(w,h);wide=w>=1100;x=r+24 if wide else r+16;right=w-24 if wide else w-16;aw=right-x
 y=head+22 if wide else head+14
 c.text(x,y,'任务工作台',22 if wide else 17,b=True)
 c.text(x,y+(34 if wide else 28),'配置、执行与反馈在同一视线内' if wide else '配置任务，查看真实运行状态',12 if wide else 11,'muted')
 ty=y+(68 if wide else 46);th=64 if wide else 44
 c.box(x,ty,aw,th,'card','line');c.text(x+16,ty+12 if wide else ty+11,'目标窗口',12,'muted')
 c.text(x+(104 if wide else 84),ty+12 if wide else ty+11,'未绑定窗口',13 if wide else 12)
 if wide:c.text(x+104,ty+35,'先选择目标，再执行需要窗口的任务',11,'muted')
 c.btn(right-(244 if wide else 202),ty+(16 if wide else 7),104 if wide else 88,'选择窗口',h=32 if wide else 30)
 c.text(right-(120 if wide else 102),ty+(22 if wide else 14),'□ 窗口置顶',12 if wide else 11)
 cy=ty+th+(20 if wide else 12);gap=20 if wide else 12;lw=round(aw*.62) if wide else round(aw*.64);rx=x+lw+gap;rw=aw-lw-gap
 lh=392 if wide else 226
 c.card(x,cy,lw,lh,'任务配置','首次 + 循环' if wide else '')
 fx=x+16;fw=lw-32
 if wide:
  c.text(fx,cy+51,'任务预设',11,'muted');c.field(fx,cy+74,fw-110,'新建任务配置');c.btn(x+lw-110,cy+74,94,'保存预设','disabled')
  c.text(fx,cy+124,'任务模式',11,'muted');c.field(fx,cy+146,fw,'首次 + 循环')
  c.text(fx,cy+196,'首次执行',11,'muted');c.field(fx,cy+218,fw-94,'不执行');c.btn(x+lw-94,cy+218,78,'查看脚本')
  c.text(fx,cy+264,'循环执行',11,'muted');c.field(fx,cy+286,fw-94,'不执行');c.btn(x+lw-94,cy+286,78,'查看脚本')
  c.text(fx,cy+346,'任务次数',11,'muted');c.field(fx+68,cy+338,88,'1');c.text(fx+184,cy+346,'超时（秒）',11,'muted');c.field(fx+266,cy+338,fw-266,'不限时')
 else:
  for yy,lbl,val in [(40,'预设','新建任务配置'),(76,'模式','首次 + 循环'),(112,'首次','不执行'),(148,'循环','不执行')]:
   c.text(fx,cy+yy+6,lbl,11,'muted');c.field(fx+40,cy+yy,fw-40-(74 if lbl!='模式' else 0),val,h=28)
   if lbl!='模式':c.btn(x+lw-82,cy+yy,66,'保存预设' if lbl=='预设' else '查看脚本','disabled' if lbl=='预设' else 'normal',h=28,n=10)
  c.text(fx,cy+194,'次数',11,'muted');c.field(fx+36,cy+186,60,'1',h=28);c.text(fx+108,cy+194,'超时',11,'muted');c.field(fx+144,cy+186,fw-144,'不限时',h=28)
 sh=176 if wide else 90;c.card(rx,cy,rw,sh,'执行状态')
 c.text(rx+16,cy+48 if wide else cy+41,'就绪',20 if wide else 16,'success',True)
 c.fit(rx+16,cy+84 if wide else cy+68,'尚未启动任务',rw-32,12 if wide else 11,'muted')
 if wide:c.text(rx+16,cy+119,'进度仅在总量已知时显示',11,'muted');c.text(rx+16,cy+144,'无总量时展示当前阶段，不猜测百分比',10,'muted')
 ly=cy+sh+gap;logh=lh-sh-gap;c.card(rx,ly,rw,logh,'最近日志','打开全部' if wide else '')
 if wide:
  c.text(rx+16,ly+59,'—',26,'muted');c.text(rx+16,ly+104,'暂无运行记录',13,b=True);c.fit(rx+16,ly+132,'开始任务后展示事件与错误',rw-32,11,'muted');c.text(rx+16,ly+162,'完整日志保留搜索、来源与导出',10,'muted')
 else:c.text(rx+16,ly+49,'暂无运行记录',11,'muted');c.text(rx+16,ly+78,'查看完整日志',11,'accent');c.text(rx+16,ly+106,'不丢失错误与执行明细',10,'muted')
 if wide:
  yy=cy+lh+20;c.btn(x,yy,96,'初始化','disabled');c.btn(x+108,yy,96,'多任务');c.btn(x+216,yy,96,'管理');c.btn(x+324,yy,96,'插件');c.text(x+438,yy+8,'新建配置保留原生工作流语义',11,'muted')
 else:
  yy=cy+lh+10
  for i,t in enumerate(['初始化','多任务','管理','插件']):c.btn(x+i*86,yy,78,t,'disabled' if i==0 else 'normal',h=27,n=11)
 c.save(f'workbench-{w}x{h}.png')

workbench(1280,800)
workbench(820,480)

# Minimum client-size: vertical scrolling content, never shrink labels or sticky operations.
c,r,head,foot=shell(600,312);x=r+12;aw=600-x-12
c.text(x,head+10,'任务工作台',15,b=True);c.text(422,head+13,'紧凑模式 · 内容滚动',10,'muted')
c.box(x,head+40,aw,38,'card','line');c.text(x+12,head+51,'未绑定窗口',11);c.btn(438,head+45,94,'选择窗口',h=27,n=11)
c.card(x,head+90,aw,126,'任务配置');c.text(x+14,head+134,'任务模式',11,'muted');c.field(x+91,head+125,aw-107,'首次 + 循环',h=28)
c.text(x+14,head+173,'任务预设',11,'muted');c.field(x+91,head+164,aw-185,'新建任务配置',h=28);c.btn(500,head+164,69,'保存预设','disabled',h=28,n=10)
# Cover viewport lower region to represent clipping by scroll area.
c.box(r,260,600-r,52,'rail',r=0);c.line(r,260,600,260);c.text(r+12,279,'就绪',11,'success');c.btn(308,271,92,'运行','disabled',h=30);c.btn(408,271,72,'暂停','disabled',h=30);c.btn(488,271,96,'停止 F12','disabled',h=30)
c.box(591,83,3,169,'line',r=1);c.box(591,87,3,49,'muted',r=1)
c.save('workbench-600x312.png')

# Editor proposal retains table and native dialog editing semantics.
c,r,head,foot=shell(1280,800,'多任务');x=r+24;right=1256;aw=right-x
c.text(x,70,'多任务',22,b=True);c.text(x,105,'步骤结构清晰，编辑与运行互不抢占焦点',12,'muted')
c.field(x,144,420,'新建工作流');c.btn(x+432,144,88,'新建');c.btn(x+532,144,88,'保存','primary');c.btn(x+632,144,88,'另存为');c.btn(right-120,144,120,'更多操作')
c.box(x,194,aw,450,'card','line');c.text(x+16,210,'执行步骤',14,b=True);c.text(x+114,213,'首次执行 / 循环执行',11,'muted');c.btn(right-122,204,106,'添加步骤')
headers=[(x+16,'序号'),(x+78,'类型'),(x+188,'名称 / 引用'),(x+622,'次数'),(x+710,'超时'),(x+820,'状态')]
c.box(x+1,249,aw-2,36,'raised',r=0)
for xx,t in headers:c.text(xx,260,t,11,'muted')
rows=[('01','脚本','初始化.py','1','不限时','未执行'),('02','脚本','循环任务.py','10','120 秒','未执行'),('03','模块','检查状态','1','30 秒','未执行')]
for i,row in enumerate(rows):
 yy=286+i*48
 if i==1:c.box(x+8,yy+2,aw-16,44,'tint','accent',r=4)
 for (xx,_),t in zip(headers,row):c.text(xx,yy+14,t,12,'accent' if i==1 else 'text')
 c.line(x+16,yy+48,right-16,yy+48)
c.text(x+16,461,'选中步骤：循环任务.py',12,b=True);c.text(x+16,491,'双击或按 Enter 打开原生步骤编辑器；拖动顺序保留稳定标识。',11,'muted')
c.btn(x+16,535,94,'编辑步骤');c.btn(x+122,535,94,'复制步骤');c.btn(x+228,535,94,'删除步骤','danger');c.btn(x+334,535,112,'运行选中步骤')
c.text(x+16,604,'蓝图示例，不读取或执行真实脚本。',10,'muted');c.text(x,666,'工作流全局、分段运行、源码及导入导出入口保留于现有编辑区域 / 更多操作。',11,'muted')
c.save('workflow-1280x800.png')

# State sheet: deterministic, visibly labeled sample states.
c=Canvas(1280,880);c.text(32,24,'交互状态与布局契约',24,b=True);c.text(32,66,'蓝图示例 · 非运行截图 · 120–220 ms 动效为初始设计范围，不代表实测响应时间',13,'muted')
for i,(ttl,label,msg,col) in enumerate([('运行中','正在执行','步骤 2 / 10 · 当前阶段来自任务事件','accent'),('停止中','正在停止','等待执行线程清理；保留原任务状态','warning'),('执行失败','执行失败','保留错误原文、当前配置与重试入口','danger')]):
 xx=32+i*416;c.card(xx,110,400,164,ttl);c.text(xx+16,159,label,19,col,True);c.text(xx+16,197,msg,11,'muted')
 if i==0:c.box(xx+16,238,368,4,'line',r=2);c.box(xx+16,238,74,4,'accent',r=2)
 elif i==1:c.btn(xx+16,232,126,'停止请求已发送','disabled',h=28,n=11)
 else:c.btn(xx+16,232,96,'查看日志',h=28,n=11)
c.card(32,298,608,188,'按钮、输入框与选择状态')
for xx,t,sty in [(48,'默认','normal'),(158,'悬停','hover'),(268,'键盘焦点','focus'),(378,'禁用','disabled'),(488,'主要操作','primary')]:c.btn(xx,352,98,t,sty,h=32)
c.text(48,407,'任务名称',11,'muted');c.field(122,399,252,'任务预设',select=True);c.btn(396,399,112,'停止 F12','danger');c.btn(520,399,96,'按下态','pressed');c.text(48,451,'按下态不改变几何尺寸；焦点轮廓不占布局空间。',11,'muted')
c.card(664,298,584,188,'数据与表单状态')
c.text(680,349,'加载',12,'accent',True);c.text(742,349,'正在读取脚本库…  不显示猜测百分比',12,'muted')
c.text(680,389,'空数据',12,'muted',True);c.text(742,389,'暂无脚本；保留导入和新建入口',12,'muted')
c.text(680,429,'错误',12,'danger',True);c.text(742,429,'读取失败：显示具体路径与错误；配置不清空',12,'muted')
c.card(32,510,1216,174,'日志与列表行为')
c.text(48,558,'时间',11,'muted');c.text(180,558,'来源 / 级别',11,'muted');c.text(356,558,'内容',11,'muted');c.line(48,584,1232,584)
c.text(48,598,'12:34:56',12,'muted');c.text(180,598,'事件日志 · 信息',12,'accent');c.text(356,598,'任务开始（示例）',12)
c.text(48,644,'用户向上滚动时停止跟随，显示新消息数量；返回底部后恢复。筛选不清空选择与滚动锚点。',12,'muted')
c.text(32,718,'尺寸与间距',14,b=True);c.text(32,751,'客户端 820×480 / 1280×800；600×312 保留固定执行栏，正文单列滚动。',12,'muted')
c.text(32,785,'4 / 8 px 基础节奏；卡片内边距 16；大窗页边距 24；控件 30–32；行高 36–48；圆角 6–8。',12,'muted')
c.text(32,827,'焦点、禁用与状态不只依赖颜色。减少动态效果时直接切换；动画可打断、不排队、不延迟业务。',12,'muted')
c.save('states-1280x880.png')

# WCAG contrast measurements for semantic text tokens.
def lum(h):
 q=[int(h[i:i+2],16)/255 for i in (1,3,5)];q=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in q];return sum(a*b for a,b in zip(q,(.2126,.7152,.0722)))
ratios={f'{fg}/{bg}':round((max(lum(C[fg]),lum(C[bg]))+.05)/(min(lum(C[fg]),lum(C[bg]))+.05),2) for fg,bg in [('text','card'),('muted','card'),('disabled','card'),('accent','tint'),('bg','accent'),('success','card'),('warning','card'),('danger','card')]}
(OUT/'contrast.json').write_text(json.dumps(ratios,indent=2),encoding='utf-8')
print(json.dumps(ratios,indent=2))

# Management popup retains the existing search and all management routes.
c,r,head,foot=shell(820,480,route='管理')
c.text(340,76,'管理功能 · 可搜索、可滚动',18,b=True)
c.text(340,114,'选择后进入原页面，不创建第二份会话。',11,'muted')
c.text(340,145,'Esc 关闭菜单，不停止正在执行的任务。',11,'muted')
c.text(340,190,'蓝图补充：240 px 宽，最大 400 px 高。',11,'muted')
c.text(340,220,'600×312 窗口使用更短视口，全部项目可滚动到达。',11,'muted')
px,py,pw,ph=72,40,240,388
c.box(px,py,pw,ph,'card','border',r=6)
c.box(px+8,py+8,pw-16,28,'bg','accent',r=5)
c.text(px+18,py+14,'搜索管理功能',11,'muted')
management=['脚本库','脚本调试','脚本录制','预设与存档','脚本仓库','简易编辑',
            '图像识别修正','坐标修正','房间设置','任务房间设置','延迟启动','脚本运行记录','动作模块']
for i,label in enumerate(management[:12]):
 yy=py+42+i*28
 if i==0:c.box(px+8,yy,pw-22,27,'tint',r=4)
 c.text(px+18,yy+5,label,11,'accent' if i==0 else 'text')
c.box(px+pw-8,py+43,3,ph-53,'line',r=1)
c.box(px+pw-8,py+43,3,270,'muted',r=1)
c.text(340,274,'项目 13：动作模块（向下滚动可见）',11,'muted')
c.text(340,306,'原顺序和业务回调保留，搜索只过滤入口。',11,'muted')
c.save('management-menu-820x480.png')

# Same existing refresh controls, with truthful cancellable scan states.
c=Canvas(820,480)
c.text(24,18,'资料库刷新 · 状态蓝图',20,b=True)
c.text(24,55,'沿用工作台初始化 / 脚本刷新入口；不新增弹窗，不改变任务执行栏。',11,'muted')
for yy,title,button,body,style in [
 (92,'刷新中','取消刷新','正在刷新资料库；保留当前列表，不显示猜测进度。','normal'),
 (176,'取消中','正在取消','已请求取消；等待扫描自然边界退出，不再启动重复扫描。','disabled'),
 (260,'已取消','初始化','资料库刷新已取消；继续使用原列表。','normal'),
 (344,'刷新失败','初始化','显示实际错误原因；保留原列表，可再次刷新。','normal'),
]:
 c.card(24,yy,772,68,title)
 c.text(40,yy+40,body,11,'danger' if title=='刷新失败' else 'muted')
 c.btn(652,yy+12,124,button,style,h=28,n=11)
c.text(24,438,'完整结果返回后才发布一次新列表并提示完成；关闭或新数据使旧回调失效。',11,'muted')
c.save('library-refresh-states-820x480.png')





