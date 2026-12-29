# 预热管理隔离验证

## 0.6.9 · 2026-12-29

Windows，Codex CLI 0.180.0-alpha.5.1。两组都模拟先用到 96%，到 100% 中断，再恢复。单周组保持原定重置日期不变，提前恢复可用额度。双窗口组恢复五小时额度时仍有周余额。每组都通过真实 CLI 送往只监听本机回环地址的临时 Codex，模型由本机固定回复服务代替。

| 运行方式 | 只有周额度 | 五小时和周额度 | 读回记录 |
| --- | --- | --- | --- |
| 只守本轮，已写下一步 | [单周](0.6.9/week-queue-checkpoint-only.json) | [双窗口](0.6.9/dual-queue-checkpoint-only.json) | 收到具体进度一次 |
| 只守本轮，没来得及写 | [单周](0.6.9/week-queue-guard-only.json) | [双窗口](0.6.9/dual-queue-guard-only.json) | 核实额度中断后收到预留内容一次 |
| 单独开启全账号自动续聊 | [单周](0.6.9/week-queue-fallback-result.json) | [双窗口](0.6.9/dual-queue-fallback-result.json) | 在中断的原对话收到“继续”一次 |
| 已写进度，同时开启全账号自动续聊 | [单周](0.6.9/week-queue-result.json) | [双窗口](0.6.9/dual-queue-result.json) | 保留已写的进度，未重复发“继续” |

每例恢复后检查两遍。先查 `transport.attempts` 确认只投递一次，再查 `readback` 的新回合从 `inProgress` 走到 `completed`，核对接收内容和队列余量。八例的临时服务均已退出。真实周额度只验到后台检查和暂停，未向日用账号投递，也未用真实 Plus 账号过夜。

## 0.6.6 · 历史验证

环境为 Windows、Codex CLI 0.180.0-alpha.5.1、全新临时目录。以下四组使用实际插件调度器和 `codex queue --resume`，传输指向专用的本地 app-server。额度和钩子事件为合成输入，模型端由固定回复的本地服务代替。未向真实账号发送消息。

| 试验 | 预期与实际 |
| --- | --- |
| [只守本轮，收到提醒并补写下一步](queue-checkpoint-only.json) | 原对话收到指定内容一次 |
| [只守本轮，没来得及补写](queue-guard-only.json) | 确认额度中断后收到预留消息一次 |
| [没有预存，开启全账号自动续聊](queue-fallback-result.json) | 观察并复核新中断，原对话收到“继续”一次 |
| [开启全账号功能，已经预存](queue-result.json) | 只投递预存内容，没有两条消息 |

每组连续检查两次，队列只接收一次。另行回读到原对话里的新回合从 inProgress 到 completed，并核对消息内容与队列清空。此处的回读使用测试服务上可辨认的唯一标记。日用页面不把“已排队”显示成“已完成”。

## 本地复查

在仓库根目录执行以下命令。单元测试用临时数据和模拟输入。可选的两个协作桥测试需要另行提供 `CODEX_WARMUP_BRIDGE_SOURCE` 和 Node.js，普通安装不需要这两项。

```powershell
New-Item -ItemType Directory -Force .state | Out-Null
Set-Location codex-warmup
python -B -m unittest discover -v
node --test ui/test-feedback.mjs
```

仓库提供单元测试、前端用例和两次验证的输出。用于独立队列实验的专用宿主不随插件分发。若只改界面，开发环境中从 ui-build 目录执行 `pnpm install --frozen-lockfile --ignore-scripts` 和 `node build.mjs --qa` 可重建离线模拟宿主页。

未涵盖真实 Plus 账号通宵触顶、真实模型主动留话的成功率、所有宿主钩子版本和异机迁移。不要把模拟数据当成服务承诺。
