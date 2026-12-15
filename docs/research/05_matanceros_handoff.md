# Matanceros 实机交接（2026-12-16）

基线 `a935ac8`。所有操作通过 Python、ACSE 和游戏日志实施。原始日志和存档备份留在本机 runtime，未提交。

## 明天优先排查

用户确认复验时孵化失败触发了全屏弹窗。上轮把停顿归因于失焦的证据不足。检查 `runtime/mat30c/run.log` 和 `runtime/mat30d/previous.log`，最后状态约 129 秒，已有一只似鸡龙、第二次孵化已开始。不要假定失败一定走合同通知路径。

1. 从 unpacked/Content0 的 components.hatchery、managers.notificationmanager、ui.controllers.notificationsgui 和实际调用点追踪孵化失败提示、槽位清理和重试条件。先加日志验证。游戏暂停后桥接 Advance 可能停止，需在暂停前处理。仅限无人值守模式，不全局解除暂停，不模拟输入。
2. `--unattended` 目前仅对 CONTRACT 和 PICK_CONTRACT 使用原版非阻塞通知逻辑。验证失败弹窗、避免重复孵化、检查合同实际接受与奖励，随后再推进 Muerta。
3. 检查选址后道路与电网是否真正可达。验证下述绕行自动执行、FastFood 新候选、ACU 和 RangerCentre 落地及长期补给。观察现金储备、评分平台期和过量科研/远征请求。

## 实测边界

- `runtime/mat30b/game.log`、`run.log`、`state.json` 是首次完整无人值守记录。启动时临时使用窗口模式，运行 `python -m ai.campaign.launch --new-campaign --unattended --campaign-dir runtime/mat30b`，随后 `python -m ai.main --autonomous --duration 1825 --campaign-dir runtime/mat30b`。复跑必须换新目录。启动器校验存档备份后开新档。
- 1814 个快帧，最大时间戳间隔 1536 ms。控制器末帧 1813.34 秒，3 只似鸡龙和 3 只三角龙全部存活，所有样本最低健康度 100%，最低饱食度 36.92%，每只都有进食回升。未记录破栏，逃逸字段不完整。地面饲料器剩余 60%。未验证耗尽后的补给。
- 约 628 秒首次盈利，末帧现金 282926，每分钟收入 19232，游客 117。岛屿评分 0.202277，后半段持平，设施评分 0。合同选择事件记录为 `pickContract nonblocking=true`。共 106 条 OBSTRUCTED 回执，包含道路、供电和其他建筑。ACU 与 RangerCentre 未建成。
- `runtime/mat30b/after-routes.log` 另含验收后分步发送的命令。观景台从门外已有路口经 (-487,-5) 接 (-443.86,-18.97)，服装店变电站经 (-478,-141) 接 (-443.605,-75.104)，两者均恢复营业，后续读到 1.53577 星、收入 69851。FastFood 未接通。这些结果不能算入无人值守的 30 分钟。
- 上述成功绕行已纳入策略，适用特定岛屿与实测坐标。最新版本 66 项测试通过，复验因弹窗中断，完整 30 分钟仍需重测。不要将此结果外推到其他岛屿。
