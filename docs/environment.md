# Phase 0 环境勘测报告与前置准备清单

> 勘测日期：2026-12-12

## 1. 本机环境勘测结果

| 检查项 | 状态 | 详细信息 |
| :--- | :--- | :--- |
| **JWE1 安装路径** | 已找到 (Steam) | `D:\SteamLibrary\steamapps\common\Jurassic World Evolution` |
| **游戏版本 / BuildID** | `1.12.4.52769` | Steam AppID `648350`，BuildID `4697449`（JWE1 最终正式版） |
| **`ovldata` 目录** | 已找到（纯净原版） | `D:\SteamLibrary\steamapps\common\Jurassic World Evolution\Win64\ovldata` |
| **已安装 DLC 内容** | 完整 | `Content0`~`Content4`, `ContentPDLC1`~`ContentPDLC6`, `Content_VoiceOver`, `FilmContent`, `GameMain` |
| **存档目录** | 已找到 | `C:\Users\Administrator\Saved Games\Frontier Developments\Jurassic World Evolution\76561198412787632` |
| **本地配置目录** | 已找到 | `C:\Users\Administrator\AppData\Local\Frontier Developments\Jurassic World Evolution` |
| **ACSE** | **未安装** | `ovldata` 与用户目录下均未发现 `ACSE` |
| **`cobra-tools`** | **未安装** | 用户目录与 Python 环境中均未发现 `cobra-tools` |
| **Python 环境** | 可用 | `Python 3.12.10` (64-bit), `pip 26.1.2`（已装 `pydantic 2.13.4`） |
| **Git 环境** | 可用 | `git 2.54.0.windows.1`，已绑定远端 `https://github.com/Haotian14/Jurassic-ai` |
| **辅助工具 (`uv`/`lua`/`7z`)** | 未安装 | Phase 1 如需本地编译/解包，可按需通过 `cobra-tools` 或 Lua 5.3 工具链补齐 |

## 2. 进入 Phase 1 前需要手动准备的工具

1. **备份原版存档（强烈建议）**
   - 复制 `C:\Users\Administrator\Saved Games\Frontier Developments\Jurassic World Evolution\76561198412787632` 到安全目录。
   - 原因：启用 ACSE 后保存的新存档在卸载 ACSE 后可能无法正常读取。
2. **下载并安装适配 JWE1 `1.12.4` 的 ACSE**
   - 来源：[OpenNaja/ACSE](https://github.com/OpenNaja/ACSE) Releases 或 Nexus Mods 上明确标注支持 **JWE1 (1.12.4)** 的 ACSE 发布包（注意不要下错成 JWE2 版本）。
   - 安装方式：解压得到 `ACSE` 文件夹，放入 `D:\SteamLibrary\steamapps\common\Jurassic World Evolution\Win64\ovldata\ACSE`。
   - 验证方式：启动游戏进入主菜单/公园，确认游戏不崩溃且 ACSE 控制台/日志正常加载。
3. **准备 `cobra-tools`（用于解包游戏 `.ovl` 中的 Lua 脚本与打包自定义 Mod）**
   - 来源：[OpenNaja/cobra-tools](https://github.com/OpenNaja/cobra-tools)（可直接克隆或下载 Release，用当前 Python 3.12 环境运行）。
   - 用途：Phase 1 需要解包 `GameMain` / `Content0` 中的 Lua 脚本以及 ACSE 自身脚本，以**100% 确认真实可用的游戏内部 API**，避免盲猜。
