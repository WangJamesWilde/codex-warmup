---
name: codex-warmup
description: 在 Windows Codex 中查看可用额度，处理“今晚继续做”“睡觉时额度恢复再接上”“给自己留下一步”“只守本轮”、续聊规则、低额度提醒、恢复后预输入、后台暂停或可选预热。只查状态时不启动后台、不保存规则。
---

# Codex 预热

## 用户授权只接着做当前任务时

1. 用 warmup_status 读后台和已有规则。需要新额度读数用 warmup_refresh。禁止用模型调用探测。没有用户明确授权消耗订阅额度、让所选对话恢复后自动接着做，不启动、不保存、不替用户同意钩子。
2. 若用户已要求启动并只做续聊，调用 warmup_enable(confirm_quota_spend=true, resume_only=true)。不要把正在运行的其他配置悄悄改成新模式。核对实际后台健康，不把开关等同于运行。账号、权限或额度不明时说明卡点，不买额度，不动凭据。
3. 仅使用当前主线程可信 ID、钩子给出的当前 ID 或经用户选定的目标。可通过 warmup_chats 核对。不可仅凭标题相似猜 ID。若不确定，让用户在管理页对应行选“只守本轮”。先看有无手动安排，不抢占旧规则。已完成、需用户决定或主动暂停的任务不续。
4. 用户要求守这一轮，先在这一轮调用 warmup_rule_save(thread_id=当前ID, message="继续", trigger="night_guard", run_limit=1, expected_revision=0, confirm_send=true)。仅新建时版本为 0。已有规则按授权核对最新消息、触发条件、版本和次数，再决定是否沿用或修改。确认返回中相应主线程的已启用单次规则。保存不代表已经发出。未完成保存时不得说已安排。
5. 低额度提示到来时，若任务确未完成且获准自己留话，照提示把进度、下一步、验收标准、停止条件写进简短消息。用 warmup_rule_save，带原 thread_id、提示给的 checkpoint_for 和 expected_revision、trigger="after_recovery"、run_limit=1、confirm_send=true。此时规则会允许正常收尾后接续。只允许额度中断时发送的授权不得放宽为预输入。遇到 conflict 停下，保留用户新版安排。无对应守护时须核对已有授权和规则，提示本身不授权。
6. 上述为单次。不要因一次同意就自动开启全账号、永久重复或预热。新一轮继续时检查已完成部分、用户后来的修改和有待确认的动作，勿重复执行不可逆操作。

## 其他请求

- 入口是 Codex 侧栏或更多中的“预热管理”。原来的“启用后台”经“确认启用”后按实际额度工作。提醒开关 warmup_warning_configure，阈值 5 或 3。UserPromptSubmit、PostToolUse 在宿主内由用户审阅信任。没有纯推理中插入提示的保证。
- 仅额度中断用 trigger="quota_stop"，正常做完后还要发的预输入用 trigger="after_recovery"。快捷启停用 warmup_rule_set_enabled，修改次数用 warmup_rule_set_mode，均核对版本。night_guard 只能单次。移除用 warmup_rule_remove，只处理点名的规则。
- 只有用户明确同意当前账号所有主对话的自动续聊，才调用 warmup_auto_resume_configure(enabled=true,confirm_send=true)。需要 PostModelRequest 钩子。关闭不撤回已投入队列的消息。
- 暂停后台用 warmup_pause。仅另行明确授权预热才启用额外的 gpt-5.6-luna 低推理请求，不能保证打开新窗口。登录启动单独控制。
- 不替用户批准权限，不唤醒计算机。结果未知先对账，不能重复发送。Aion 协作必须走已配置的桥，不在归属不明、桥不可用、协作过期时普通回退。详见 ../../README.md。
