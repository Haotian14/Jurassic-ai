# Jurassic-ai

面向 **《侏罗纪世界：进化》1 代（Jurassic World Evolution 1，PC / Cobra 引擎）** 的内部接口规划型 AI 公园管家。

本项目不走纯视觉键鼠路线，而是采用 **“游戏内桥接层（ACSE + Lua Mod）+ 游戏外规划大脑（Python）”** 的双层架构，目标是打造高效率、模块化、工业化自动经营并冲击五星评分的 AI 管家。

## 核心架构

1. **游戏内桥接层 (`mod/`)**
   - 基于 **ACSE (Awesome Cobra Script Extender)** 编写自定义 Lua Mod。
   - **状态导出（眼）**：周期性读取游戏内部实时状态（资金、评分、电网、恐龙实体状态、建筑、天气/灾害预警等），序列化为 JSON 写入本地交换目录。
   - **指令执行（手）**：轮询外部下发的结构化动作指令，调用游戏内部 Lua 接口执行，并回写执行确认（Ack）。
2. **协议层 (`protocol/`)**
   - 定义游戏内 Mod 与外部 Python 规划器之间的版本化 JSON 协议（状态快照、动作指令集、执行回执与原子读写约定）。
3. **游戏外规划层 (`ai/`)**
   - **应急反射层（最高优先级）**：规则状态机处理风暴避难所、恐龙破笼 ACU 麻醉、生病/断电/缺饲料自动派车。
   - **经营优化层**：恐龙评分性价比、最优混养配比、研发与孵化策略。
   - **空间布局求解器**：可建区域网格化、模块化围栏与高覆盖率配套设施布局。

## 目录结构

```text
Jurassic-ai/
├── mod/          # JWE1 ACSE Lua Mod 源码、探针脚本与安全部署脚本
├── ai/           # Python 规划器（状态监听、应急反射机、经营优化、空间规划）
├── protocol/     # 状态 / 指令 / 回执 JSON 协议规范与 Schema
├── docs/         # 环境勘测报告、API 逆向笔记与设计文档
├── .gitignore
└── README.md
```

## 阶段进度

- [x] **Phase 0**：环境勘测与项目初始化（目录结构、`.gitignore`、`README.md`、v0.1 协议草案）
- [x] **Phase 1**：打通数据导出管道（眼）——实测内部接口、最小 Lua Mod 导出资金与恐龙状态、Python 实时监听打印
- [x] **Phase 2**：打通基础控制与应急反射层（AI 副驾驶）——指令通道 + 避难所/ACU/巡逻队应急状态机
- [x] **Phase 3**：经营优化与自动建造探索——恐龙 ROI/混养规划器、模块化工业布局求解器、孵化场接口接入与建造 API 逆向定位
- [x] **Phase 4**：Protocol v0.2 分频遥测（`JAI_FAST`/`JAI_DELTA`/`JAI_MACRO`/`JAI_MAP`）、统一数字孪生 `WorldModel`、单写者 `TacticalExecutor`（P0 抢占/退避/熔断）与 `CampaignAutomationController`（遗体清理/化石出售与提取/远征派遣）
- [x] **Phase 5**：实机验证异步自动建造器（`JurassicAIBuilder.lua`：`build_place`/`fence_place`/`network_place`/`terrain_brush`）、12 候选螺旋地形微调重试、实时 `BuildableMap` 选址求解器与 Layer 3 五星瓶颈优化器（`StrategicOptimizer`）
- [x] **Phase 6**：全战役自主闭环——真实网络元素 ID（`WireElement`/`PylonElement`/`FlatFancyPathElement`）、Layer 2 战役阶段状态机（`CampaignPhaseFSM`）、三部门声望防破坏平衡器（自动请领/接取/领取合同）、跨岛自动切换（`island_switch`）与断点持久化（`runtime/checkpoint.json`）

## 开发约束

1. **严禁编造游戏内部 API**：所有 Cobra/ACSE Lua 接口必须以官方文档、开源 Mod 或本地解包脚本与探针实测为准。
2. **安全操作游戏目录**：向 `Win64\ovldata` 写入或部署 Mod 前必须先备份存档、明确变更路径并保留一键回滚方案。

详见 [docs/environment.md](docs/environment.md) 与 [protocol/README.md](protocol/README.md)。
