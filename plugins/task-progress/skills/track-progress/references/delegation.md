## 协作原则

Cindy 默认按下文使用宿主原生派发。只有任务需要把后续轮次交给同一执行会话并保留上下文时，Cindy Lead 才走 [Cindy Orca Worker 路由](cindy-orca-worker.md)，以 `main_session` 记录协调和验收。任务复杂、横跨多个阶段或只需向当前 attempt 补充信息，不单独构成使用 Orca 的理由。Orca Worker 内部及非 Cindy 宿主沿用原生流程。

### 主会话与子智能体的职责边界

- **主会话是任务负责人和验收者。**主会话负责目标、计划与拆分、选择和派发执行者、协调依赖与文件归属、跨任务决策、接受或退回结果、综合验收与用户汇报。集成责任包括判断接口和冲突处理方案；复杂集成实现和专门验证仍默认委派。分组/root 的综合验收只能声明 `assignment.execution_mode=main_session`，并提供非空摘要与可复核证据。
- **子智能体是受委派的执行者。**它可在明确派发范围内深入分析、实现、多文件改动、专门验证或评审，更新获派叶节点并提交结果与证据；不得重分配全局计划、接受自己的结果、验收父/root 或更新兄弟节点。完成报告写明改动文件、验证命令与结果、证据及剩余风险，由主会话单独复核。恢复或 fork 不转移父任务所有权；只沿用明确交接的节点，不另建重复主 root。
- **先做执行者分配，再开始工作。**`planned_assignment` 保留计划分工，`assignment` 记录当前 attempt；启动不能静默更换 `execution_mode`。pending 叶节点改变分工用 `reassign_task`，由主会话声明 reviewer 并记录具体 reason；运行中先协调停止，已结束任务要改变计划则显式重规划。
- **复杂工作默认委派；同一结果链保持 owner 连续。**复杂分析、实现、多文件改动、专门验证、独立评审默认由子智能体执行，只有一个 ready 节点或只能串行也适用。紧密耦合任务可把调查、修复和局部核验整体交给同一个 worker；阶段变化本身不要求新开 agent。出现独立结果、独立 owner 或需要单独验收时再拆节点。独立验证确有必要时另派 verifier；共享文件先声明 owner 并串行交接。不能只以有依赖、文件冲突或需要集成为主会话包办复杂工作的理由。
- **主会话定义边界，worker 安排范围内步骤。**主会话给出目标、结果边界、依赖和资源/文件约束。worker 可在范围内决定命令顺序、调查路径及局部核验，并随结果提交摘要、证据和剩余风险；若发现新的独立结果、扩大影响面或需新执行者，应先回到主会话调整计划。worker 不改兄弟节点、不接受自己的提交，也不擅自扩大用户授权。
- **主会话自执行是明确例外。**短小低风险操作、协调决策与验收可自执行；确实不可交接的复杂工作要记录具体限制（如环境没有可用委派工具及哪些能力无法交接）。在计划和启动的 assignment 中填写非空 `self_execution_reason`，可用 `complexity=simple|complex` 记录判断；已显式记录 `atomic_reason` 的原子 root 除外。失败或修改优先反馈给原 agent；主会话接管必须走显式分工变更，不能以重试偷偷改角色。不要用泛化原因或等执行十分钟后才决定是否委派。
- **显式记录每个子任务的预期执行者。**调用 `decompose_task` 时，每个子任务都必须提供 `assignment.execution_mode`；委派给原生子智能体的叶节点设为 `subagent`，主会话直接执行或负责 Orca 协调验收的叶节点设为 `main_session`。分组节点设为 `main_session`，表示主会话负责该组的协调与综合验收；其子节点仍可分别分配给子智能体。这里记录的是节点的计划执行者，不转移根任务的总负责人职责。准备实际启动时再在 `update_task` 中记录本次 attempt 的派发工具、完整任务文本、模型和思维强度。

开始前明确目标、交付物、约束和验收条件，将工作拆成可检查任务，标明父子关系、依赖、执行者和可并行项。有依赖的任务按顺序推进；独立任务按上述规则分派。主会话负责拆分、派发、协调、集成、验收和维护进度。

每批创建新 agent 前，展示其工具标识与中文名称、完整派发文本、上下文策略、模型来源和推理强度来源。独立探索优先 fresh（明确 `fork_turns="none"`）；仅当 spawn 工具确实接收完整继承上下文时才传 `fork_turns="all"`。follow-up 复用现有 owner/thread 的上下文，除非该宿主调用明确提供相应参数，否则省略 `fork_turns`。未明确选择时省略，不能自动补值。派发文本必须自包含，写清背景、目标、约束、路径和验收条件。共享写入先定文件 owner 并串行交接。

插件保存任务与派发记录、校验计划角色及状态转换；实际创建、联系和等待子智能体由主会话调用协作工具完成。记录 assignment 不代表已派发。`execution_mode`、reviewer、agent ID 都是调用方声明，HTTP Bearer 仅证明持有服务凭据，不能认证主/子会话身份。attempt/instance ID 防止迟到更新，不是角色授权凭证；插件不能拦截其他工具中的实际工作，也不能保证调用者遵守获派文件边界。旧记录的未认证身份或未记录验收保持未知，不回填虚构接受记录。

每个执行尝试启动时，必须在 `assignment` 中记录 `execution_mode`。先读 `get_progress(view="overview")` 的顶层 `protocol_capabilities`；仅在返回 `assignment_sources_v1` 后使用 `model_source` / `reasoning_effort_source`，仅在返回 `fork_context_v1` 后依其新语义记录 `fork_turns`。有明确选择值可省略 source（服务端按值只读推为 explicit），继承默认填 `inherited` 且不带具体值，未获知填 `unknown` 或省略；两项来源独立。值仍是调用方填报，未受 Codex 宿主核验。未返回能力标志时使用旧客户端可行路径，不发送新字段。

投递与执行唤醒要分开：`collaboration.send_message` 和发往 thread 的消息只说明消息已投递，不表示 idle owner 已唤醒，也不能据此启动新的 Task Progress attempt。owner 仍在当前 attempt 工作时可把消息作为该 attempt 的上下文；需要开始新一轮并复用同一执行会话时，Cindy Lead 走 [Orca 路由](cindy-orca-worker.md)；原生流程适用的会话使用实际 follow-up 工具（如 `collaboration.followup_task`），再为新 attempt 记录配置并绑定明确 owner。不要重复派发相同结果链给新 agent。

状态更新保留目标、owner、约束和当前决定即可；完整派发文本、实际调用和执行回执已在任务账本中。用户需要时再展示长工具参数和历史证据，不因一般进展重印完整派发包。
