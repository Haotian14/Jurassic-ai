# ai/ — 游戏外规划大脑（Python）

本目录存放运行在游戏外部的 Python 规划系统（目标运行环境：Python 3.12+）。

## 规划模块（Phase 1 起逐步填充）

- `bridge/`：状态快照监听、Schema 校验（Pydantic v2）与原子指令下发
- `emergency/`：高优先级应急反射状态机（风暴避难所、破笼 ACU 麻醉、医疗/维修/补料）
- `optimizer/`：恐龙评分性价比、混养配比、孵化与研发优化
- `layout/`：可建区域网格化与模块化工业布局求解器
