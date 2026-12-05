---
name: open-progress-widget
description: 在 macOS 打开可置顶的 Task Progress 原生浮窗，默认定位当前会话的任务，支持切换任务或最多8项平铺。用于 Codex CLI 和其他已接入同一本机服务的 Agent；不打开浏览器；支持用户手动批量归档目录记录，不修改任务执行状态。
---

# 打开任务进度浮窗

使用现有 Task Progress 账本，不初始化新任务、不复制计划。默认打开当前会话正在跟踪的任务，不能因为未指定参数就选最近更新的其他任务或上次查看的任务。

先从本会话最近成功的 Task Progress 回执或已恢复的工作上下文取得 `session_id` 和 `task_instance_id`。已有准确实例身份时复用；仅有会话 ID 时，调用 `get_progress(view="overview")` 读取当前实例 ID。用户明确指定其他任务时，以用户指定为准。

执行随附脚本，传入已确认的两个 ID；将 `<skill-dir>` 替换为本文件的真实目录：

```sh
python3 "<skill-dir>/scripts/open_progress.py" --session "<session_id>" --task-instance "<task_instance_id>"
```

命令直接打开 macOS 原生窗口，默认黑色并置顶。左侧列出本机后台服务中的当前、并行及历史任务；右侧复用原版面板。支持单任务查看与最多8项平铺，只有选中卡片可以滚动内部内容。置顶、窗口大小和主题从左栏操作。侧栏默认展开，缩小窗口不自动折叠，由用户手动收起和展开。关闭窗口不停止任务。

ID 必须来自成功回执或本会话已恢复的上下文，不能使用宿主聊天 ID 或猜测值，也不能扫描其他会话来代选。只有当前会话没有可确认的 Task Progress 身份，或用户明确要求只打开任务总览时，才省略两个参数打开列表，并说明没有定位到本会话。已确认的任务读取失败时如实报告，不静默改选其他任务。

列表按接入宿主隔离，不按模型名称区分。Codex 与 DeepSeekRuntime 分别使用 `--source codex` 或 `--source dsh`；来源不明的旧记录使用 `--source unknown`，不会被推断为任何宿主。详情、搜索、历史与总数保持同一来源。

当宿主没有可信的会话完成信号时，用户可在单任务页面顶部选择“确认会话已结束”，核对任务与提示后再次确认。此操作只记录用户确认并将该实例放入历史，不改变子任务状态、执行结果或验收；未解决任务仍未解决。任务内容变化后原确认不再生效，需重新查看并确认；审计记录保留。此入口适用于用户确认会话结束，不代替按任务协议完成和验收工作。

## 明确关联 Codex 会话

只有用户明确希望关联时，才使用本机配置域中的确切 Codex thread UUID 和 Task Progress 回执中的 `session_id`、`task_instance_id`。先运行下面的命令查看配置目录、线程预览、工作目录及任务名称；让用户核对后，再在同一命令末尾加 `--confirm-token "<confirmation_token>"` 执行绑定。确认令牌仅可使用一次，5 分钟过期；配置域、线程预览或任务名称变化时须重新预览。不要将令牌写入公开日志。`<plugin-dir>` 为本插件目录；独立复制的 Skill 不含此脚本。

```sh
python3 "<plugin-dir>/codex_session_binding.py" bind --codex-home "$HOME/.codex" --thread "<thread UUID>" --session "<session_id>" --task-instance "<task_instance_id>"
```

只支持本机目录和当前用户拥有的 `state_5.sqlite`，不猜测当前线程或配置域。Codex 列表读取会异步轮转重试绑定，错误显示在侧栏；也可用 `sync --session "<session_id>" --task-instance "<task_instance_id>"` 查看原因并手动重试。配置目录或数据库被替换，或 `config.toml`、`auth.json` 内容变化（包括凭据刷新）时同步失败，原绑定不自动转移；未归档绑定可用 `unbind --session "<session_id>" --task-instance "<task_instance_id>" --confirm-thread "<旧 thread UUID>"` 停用并保存旧记录。需要恢复已有宿主归档的绑定时，人工核对后用 `recover-archive --session "<session_id>" --task-instance "<task_instance_id>" --confirm-thread "<旧 thread UUID>"`；此命令将绑定与 Codex 归档标记保存为审计记录，保留手工归档标记，意外中断时重新运行同一命令。之后可重新预览并选择绑定。归档只是目录展示，不修改任务状态或代表成功；宿主解除归档后已有标记不会自动撤销。数据库身份依赖 inode，无法检测同一 inode 上的原地覆盖，也不能识别系统钥匙串内的账号变化；不要原地替换数据库或改变钥匙串身份后沿用绑定。

## 服务与平台

需要有桌面的 macOS、Python 3 和 Xcode Command Line Tools。原生窗口首次编译后缓存。其他系统或远程无桌面环境不改用浏览器，也不声称窗口已在用户电脑显示。

服务尚未启动或版本过旧时，随插件安装且能找到同包服务代码的脚本加 `--ensure-service`，用该包安装或更新并启动本机服务。独立复制的 Skill 不含后台服务，需先安装 Task Progress；已有服务可直接连接。`--port`、`--state-dir` 仅供已明确的隔离服务设置使用，不猜凭据目录或扩大监听范围。

`--check` 只检查服务访问与任务定位，不创建窗口。正常命令返回 `window_opened`、实际原生进程ID与 `always_on_top`；窗口回执只证明窗口已创建，不能据此声称特定任务已经加载或执行完成。服务管理凭据和内部访问链接不得输出、存入长期记忆或公开发布。

## 使用边界

只在用户要求打开或重开时执行，不随每次状态更新反复创建窗口。窗口独立读取最新数据，查看与切换不改变正在执行的任务或前台请求。批量归档只改变目录展示，保留原始任务和执行状态；它不表示宿主会话已归档或任务已完成。任务来源限于同一本机 Task Progress 后台服务中对应接入宿主的记录，其他宿主及独立数据源不会自动汇入。

导出按钮使用原版面板生成 Excel 与 HTML，由原生窗口确认保存到 `Downloads/Task Progress Exports`。不要把打开窗口当作任务验收或清理依据。
