# mod/ — 游戏内桥接层（ACSE + Lua Mod）

本目录存放面向 **Jurassic World Evolution 1 (`1.12.4`)** 的 ACSE Lua Mod 源码、内部 API 探针脚本以及打包/部署辅助脚本。

## 规划结构（Phase 1 起逐步填充）

- `src/`：Lua Mod 源码（状态导出器、指令轮询执行器、API 探针）
- `scripts/`：安全部署与回滚脚本（仅操作独立 Mod 目录，严禁覆盖游戏原生 `Content*` / `GameMain`）

## 安全部署原则

1. 本仓库 **不提交** 任何解包后的游戏原生 `.ovl` / `.ovs` / 编译字节码文件。
2. 每次部署到 `D:\SteamLibrary\steamapps\common\Jurassic World Evolution\Win64\ovldata` 前，必须明确目标子目录（如 `ovldata\JurassicAI\`）并确保删除该子目录即可 100% 回滚。
3. 使用 ACSE 修改存档前，务必先备份 `C:\Users\Administrator\Saved Games\Frontier Developments\Jurassic World Evolution\`。
