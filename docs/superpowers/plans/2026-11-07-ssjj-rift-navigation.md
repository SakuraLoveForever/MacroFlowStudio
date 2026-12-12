# 次元裂隙局内导航实施计划

> **For agentic workers:** Use test-driven development and verify the offline bake, runtime path queries and player control separately.

**目标**　从同一张地图上可达的实时位置出发，等待结算圈出现，自动规划和行走，读取战斗结果。首张验证图为星际漫游「通讯室」126002。

**方案**　离线从本机游戏地图碰撞资源生成三维网格。进图后读取已发布的出口和角色坐标，经本地 Detour 规划完整路线，由 Macro 已有的播放器控制移动。运行入口复用「Python 逻辑」，不改窗口布局。

- [x] 核对 SCE 碰撞标志与角色尺寸，使用固定版本 Recast WASM 烘焙网格。以随机可行走点和实机留存坐标查询完整路径。
- [x] 通过本机内存插件只读查询出口和同局胜负状态。在播放器内等待圈出现，校验地图和角色状态，并只在可恢复的路线中断后有限重算。
- [x] 通过现有 Python 动作入口执行，覆盖等待、停止、无路、换图和结果判定。验证完记录命令、首张图覆盖范围与实机限制。
