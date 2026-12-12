# 像素取色

普通 Python 脚本可以调用 `ctx.get_color(x, y)` 读取桌面上一个像素，返回大写 `#RRGGBB`。传入与 `ctx.exists` 识别区域一致的录制桌面整数坐标。播放器会缩放坐标，并检查坐标是否位于指定的运行显示器。取色只抓取一个像素，不触发键鼠输入。

```python
def main(ctx):
    color = ctx.get_color(120, 74)
    ctx.log(color)
```

使用 `run.bat script detect-color IMAGE X Y` 从图片文件取色。坐标从左上角 `(0, 0)` 开始，`X` 为列，`Y` 为行。

```powershell
.\run.bat script detect-color ".\截图.png" 120 74
```

示例输出

```json
{"x": 120, "y": 74, "color": "#A3210B"}
```

图片读取失败或坐标越界时，命令在标准错误输出原因，退出码为 2。
