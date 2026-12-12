# Jurassic-ai 通信协议规范 (`v0.1.0-draft`)

本目录定义 **游戏内桥接层（ACSE Lua Mod）** 与 **游戏外规划层（Python AI）** 之间的结构化 JSON 通信协议。

> **重要说明**：当前 `v0.1.0-draft` 为架构设计与字段约定草案。具体哪些字段可在游戏内直接读取、哪些指令接口实际可用，将在 **Phase 1 / Phase 2** 通过解包脚本与 ACSE 探针实测后逐项核验并收敛。

## 1. 文件清单

- [state.schema.json](state.schema.json)：游戏内状态快照（Mod → Python）
- [command.schema.json](command.schema.json)：动作指令批次（Python → Mod）与执行回执 Ack（Mod → Python）

## 2. 传输机制与原子性约定

考虑到 JWE1（Cobra 引擎）内置 Lua 环境默认不含第三方 Socket 库，**Phase 1 优先采用本地文件交换（File IPC）**，统一读写仓库根目录下（或配置指定的）`runtime/` 目录：

| 文件名 | 方向 | 写入方 | 读取方 | 用途 |
| :--- | :--- | :--- | :--- | :--- |
| `state.json` | Mod → AI | Lua Mod | Python | 周期性导出游戏实时状态快照（建议 1~2 Hz，应急事件可触发即刻导出） |
| `command.json` | AI → Mod | Python | Lua Mod | 下发结构化动作指令批次 |
| `ack.json` | Mod → AI | Lua Mod | Python | 回报每个 `cmd_id` 的执行状态（成功 / 拒绝 / 未支持 / 报错） |

### 原子写入与幂等规则
1. **原子替换**：写入方先写入 `*.tmp` 临时文件并 `flush`/`close`，再通过重命名替换目标文件，防止读取方读到半截 JSON。（*注：Phase 1 需通过探针实测 JWE1 Lua 的 `io` / `os.rename` 权限；若受限则降级为单调递增序列文件。*）
2. **序列号与去重**：
   - `state.json` 携带单调递增的 `seq`，Python 仅在 `seq` 变化时触发新一轮决策。
   - `command.json` 携带全局唯一 `batch_id` 与每条指令的 `cmd_id`，Lua Mod 记录已处理的 `batch_id` 避免重复执行同一批次。
3. **指令过期（TTL）**：每批指令携带 `ttl_ms`（应急指令建议 3000~5000ms），避免游戏暂停或卡顿恢复后误执行过时操作。

## 3. 分阶段字段落地计划

为避免前期协议过重，Schema 中除基础元信息外，各子域均允许增量填充（nullable / optional）：

- **Phase 1（最小闭环）**：`meta` + `park.cash` + `dinosaurs[]`（`id`, `species`, `health`, `comfort`, `food`, `water`, `position`）
- **Phase 2（应急副驾驶）**：补全 `weather`、`alerts[]`、`power`、`buildings[]`（避难所/饲料/围栏受损状态），接入 `command.json` 与 `ack.json` 的应急指令集
- **Phase 3（经营与自动建造）**：补全 `park.ratings`、孵化场队列与可建区域查询，扩展经营与建造类指令
