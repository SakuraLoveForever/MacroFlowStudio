# 雷姆主题素材

2026-10-27 新增五张内置 imagegen 生成的透明 PNG，连同原有素材覆盖六个主页面。原始生成结果保留在 Codex generated_images，项目使用此目录内的副本。运行时按页面与高度缓存，不含动画与下载。

| 页面 | 文件 | 姿态 |
|---|---|---|
| 工作流 | `rem-portrait.png` | 手持蓝色笔记本 |
| 脚本 | `rem-scripts.png` | 钢笔与打开的笔记本 |
| 模块 | `rem-modules.png` | 双手捧蓝色水晶 |
| 插件 | `rem-plugins.png` | 手持小齿轮饰物 |
| 日志 | `rem-logs.png` | 阅读记录册 |
| 设置 | `rem-settings.png` | 整理花朵发饰 |

新增素材共同提示原文（其中 `{pose}`、`{page}` 按下列列表替换）：

> Create one production sidebar character asset: Rem from Re:Zero, recognizable light ice blue bob haircut covering one eye, blue visible eye, pink crossed hairpins and white floral maid headdress, modest classic black and white maid dress with high neckline. {pose}. Refined elegant Japanese anime illustration, clean delicate linework, soft cool blue lighting, polished shading, three-quarter body portrait visible from head to below waist. Entire head, hands and prop fully inside frame with minimal transparent margin. Isolated single character, genuine transparent background, no scenery, no text, no watermark. Tall portrait composition. Save usable local PNG. Asset purpose MacroFlow {page} page.

- scripts: holding a fountain pen and small open notebook, thoughtful slight head tilt
- modules: holding a small blue crystal in cupped hands, attentive curious expression
- plugins: holding a tiny elegant mechanical gear ornament, cheerful gentle smile
- logs: reading a little closed-edge report book, calm focused expression
- settings: adjusting her white flower hair ornament with one hand, soft composed smile

`rem-portrait.png`：内置 imagegen 生成的透明 PNG，供 Qt 雷姆主题的导航留白区使用。不是软件截图，也不是已实现界面的验收证据。应按实际显示尺寸缓存缩略图，不能增加定时重绘或运行时下载。

生成提示（原文）：

> Create a polished anime character decoration asset for a desktop productivity application's left navigation rail. Rem from Re:Zero, recognizable short pale ice-blue bob covering one eye, blue eyes, small white flower hair accessory, classic modest black-and-white maid outfit. Waist-up portrait, gentle confident welcoming smile, facing slightly toward the right, holding a small closed blue notebook. Elegant crisp Japanese anime key-visual illustration, refined blue-white palette, soft cool rim light, extremely clean silhouette. No text, no logo, no watermark, no scenery, no panel, no UI, truly transparent background. Entire hair and torso fully in frame with generous transparent margins. Suitable scaled to about 150 by 160 pixels without losing silhouette; professional tasteful restrained decoration, not fanservice.
