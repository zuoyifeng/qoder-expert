# Expert Squad 协调规范（Coordination Spec）

> 本规范定义「Leader + 多专家并行」多智能体系统的核心契约。它**与语言无关**——
> 只要遵守下面的消息格式、任务对象、调度规则，任何 LLM agent 运行时都能实现。
> TypeScript 参考实现见 `runtime/`，数据结构见 `schemas/types.ts`。

---

## 0. 设计原则（从 Qoder 逆向得出）

| 原则 | 含义 | 对标 Qoder |
|------|------|-----------|
| **单 Leader 调度** | 只有一个编排智能体负责拆任务、分角色、汇总结论 | Experts Mode 的 Leader |
| **专家上下文隔离** | 每个专家在独立上下文窗口运行，互不污染 | "各自独立的上下文工作" |
| **并行 = 一次多委派** | Leader 在一轮响应里产出 N 个 `dispatch_task`，运行时并发执行 | Task 工具多 tool_use |
| **任务持久化** | 任务对象落盘，进程崩溃可恢复 | tasks/N.json |
| **收件箱异步通信** | 专家与 Leader 通过 inbox 解耦，而非同步返回 | inboxes/leader.json |
| **角色即提示词** | 角色差异完全由 system prompt 定义，运行时只管路由 | 各 agent 系统提示词 |

---

## 1. 会话（Session）生命周期

一个 Session = 一次「专家团」任务的总容器。

```
创建 ──→ 接收用户需求 ──→ Leader 规划 ──→ 派遣专家(可并行) ──→ 收件箱汇总
   │                                                          │
   │                                                          ▼
   │◄──────────────── 用户反馈 / 返工 ◄────────────────── Leader 回复用户
   │
   └──→ 完成 / 暂停（可从落盘状态恢复）
```

**状态机**：`active` → `paused` → `active` → `completed` | `failed`

> 关键：Session 的**每一次状态变更都必须落盘**。这是「可恢复」的基础——
> 进程重启后，运行时从 `<sessionDir>/session.json` + `tasks/` 重建状态，
> 把所有 `in_progress` 的任务标记为 `pending` 重新入队（因为执行中断了）。

---

## 2. 数据对象（与 Qoder 结构一一对应）

### 2.1 Session 元数据 → `session.json`

```jsonc
{
  "sessionId": "33efa681-f640-48de-b4c4-c74092bb5256",
  "name": "Experts Team",
  "description": "用户需求的简述",
  "version": "v1",
  "status": "active",
  "members": [
    { "teamId": "leader", "name": "Leader", "role": "leader", "model": "" },
    // 专家按需动态加入（首次被派遣时注册）
    { "teamId": "alex",  "name": "Alex",  "role": "researcher", "model": "gpt-4.1" }
  ],
  "createdAt": "2026-06-17T12:00:00+08:00",
  "updatedAt": "2026-06-17T12:05:00+08:00"
}
```

### 2.2 任务对象 → `tasks/<id>.json`

任务是 Leader 分配给专家的**最小工作单元**。

```jsonc
{
  "id": "1",
  "sessionId": "33efa681-...",
  "subject": "重写设备态势页面左面板",          // 简短标题（≤40字）
  "description": "将 LeftPanel.vue 从客流监测改为设备综合统计...", // 详细需求
  "status": "pending",                       // pending|in_progress|completed|failed|blocked
  "owner": "lee",                            // 执行专家的 teamId（未分配时为 null）
  "agentRole": "coder",                      // 角色类型，决定用哪套提示词
  "dependencies": [],                        // 依赖的其他 task id（空=可立即并行）
  "result": "",                              // 完成后的输出（也可指向 experts/<id>.output）
  "activeForm": "重写左面板为设备综合统计",     // 进行中的展示文案
  "createdAt": "2026-06-17T12:00:00+08:00",
  "updatedAt": "2026-06-17T12:02:00+08:00"
}
```

**`dependencies` 是串行门的唯一机制**：`[2,3]` 表示必须等任务 2、3 完成后才能执行任务 1。
没有依赖的任务 → 可并行。这是 Leader 表达「先调研再编码」「编码完再验证」的方式。

### 2.3 收件箱 → `inboxes/<teamId>.json`

每个成员（Leader + 各专家）各有一个 inbox，**全双工异步通信**。

```jsonc
{
  "teamId": "leader",
  "messages": [
    {
      "messageId": "0a451c51-...",
      "from": "lee",                    // 发送者 teamId
      "to": "leader",                   // 接收者
      "type": "result",                 // notification|result|question|handoff
      "summary": "左面板重写完成",        // 一句话摘要（Leader 扫读用）
      "text": "Agent Lee has completed...",  // 完整正文
      "taskId": "1",                    // 关联任务
      "read": false,                    // 是否已读
      "timestamp": "2026-06-17T12:02:00+08:00"
    }
  ]
}
```

**为什么用收件箱而不是同步返回？**
1. 专家执行可能很慢，同步阻塞会浪费 Leader 的并发槽位
2. 专家遇到问题可以 `type: "question"` 反向询问 Leader，Leader 下一轮处理
3. 落盘的收件箱 = 审计日志，可追溯整个协作过程

---

## 3. 角色系统（Role）

| Role | 职责 | 工具权限 | 典型场景 |
|------|------|---------|---------|
| `leader` | 调度编排，不直接干活 | 只读 + `dispatch_task` | 全程 |
| `researcher` | 只读调研，理解现状 | 只读（grep/read/glob） | 编码前摸底 |
| `planner` | 设计方案、拆任务 | 只读 + 写 markdown | 复杂需求先出方案 |
| `coder` | 写代码 | 全读写（写文件/执行命令） | 真正改代码 |
| `reviewer` | 审查变更 | 只读 + git diff | 编码后审查 |
| `tester` | 验证（编译/测试/构建） | 只读 + 执行命令 | 收尾验证 |

**角色 = 提示词 + 工具集**。运行时通过 `agentRole` 路由到对应提示词，并裁剪可用工具。
这是「最小权限」原则——researcher 没有 `write_file`，从提示词和工具两层兜底。

> 新增角色零成本：在 `prompts/` 加一个 `.md`，在角色表登记一行，运行时自动可用。
> 见 `prompts/template.md`。

---

## 4. 核心调度机制：Leader 编排循环

```
用户消息
   │
   ▼
┌─────────────────────────────────────────────────┐
│  Leader LLM 调用                                  │
│  输入 = Leader 提示词                             │
│       + 收件箱未读消息（专家汇报/用户反馈）        │
│       + 当前所有任务的状态快照                     │
│  工具 = [dispatch_task, query_expert, finish]    │
└─────────────────────────────────────────────────┘
   │
   ▼  Leader 在【一轮响应】里可能产出 0~N 个 dispatch_task
┌─────────────────────────────────────────────────┐
│  解析响应，提取所有 dispatch_task 工具调用          │
│  ↓                                               │
│  对每个 dispatch：                                │
│    1. 创建 Task 对象（落盘，status=pending）       │
│    2. 若无依赖 → 立即可执行                       │
└─────────────────────────────────────────────────┘
   │
   ▼  ★ 并行的本质 ★
┌─────────────────────────────────────────────────┐
│  const results = await Promise.all(              │
│    readyTasks.map(t => runExpert(t))             │
│  )                                               │
│  // 多个无依赖任务并发执行，各跑独立 LLM 上下文     │
└─────────────────────────────────────────────────┘
   │
   ▼  每个专家完成后
┌─────────────────────────────────────────────────┐
│  专家结果 → 写入 task.result + 落盘 experts/<id>.output │
│  发 type:result 消息到 leader 收件箱              │
└─────────────────────────────────────────────────┘
   │
   ▼
┌─────────────────────────────────────────────────┐
│  Leader 下一轮：读收件箱 → 汇总/派下一批/回复用户  │
│  循环直到 Leader 调用 finish                      │
└─────────────────────────────────────────────────┘
```

### 4.1 `dispatch_task` 工具的参数契约

```jsonc
{
  "name": "dispatch_task",
  "input_schema": {
    "type": "object",
    "properties": {
      "role":       { "type": "string", "enum": ["researcher","planner","coder","reviewer","tester"] },
      "subject":    { "type": "string", "description": "任务标题（≤40字）" },
      "prompt":     { "type": "string", "description": "给专家的完整指令" },
      "expertName": { "type": "string", "description": "可选：指定专家人名，不填则自动分配" },
      "dependsOn":  { "type": "array", "items": { "type": "string" }, "description": "依赖的 taskId 列表" }
    },
    "required": ["role", "subject", "prompt"]
  }
}
```

### 4.2 并行规则（强制）

1. **Leader 若要让 N 个专家并行**，必须在**同一次 LLM 响应**里返回 N 个 `dispatch_task` 工具调用。
   ——这是「一次多委派」协议。运行时检测到多个 tool_use 就 `Promise.all`。
2. **不能跨轮假装并行**：分两轮各派一个 = 串行，不是并行。
3. **并行任务之间必须无依赖**：Leader 负责保证 `dependsOn` 正确，运行时不强制校验但会记录告警。

### 4.3 串行门（何时不能并行）

Leader 通过 `dependsOn` 表达先后：
- 「先调研再编码」→ 编码任务 `dependsOn: ["<调研taskId>"]`
- 「编码完再验证」→ 测试任务 `dependsOn: ["<编码taskId>", ...]`

运行时维护一个**就绪队列**：每轮结束、或某任务完成时，重新扫描所有 `pending` 任务，
把 `dependencies` 全部 `completed` 的提升为 `ready` 并入队执行。

---

## 5. 上下文隔离（Context Isolation）

**每个专家 = 一个独立的 LLM 会话**，规则：

1. 专家只看到：自己的 system prompt + Leader 派给它的那条 `prompt` + 自己的工具调用历史。
2. 专家**看不到**其他专家、看不到 Leader 的内部思考、看不到用户原始对话历史。
3. 专家需要的背景信息，由 Leader 在 `dispatch_task.prompt` 里**显式提供**（这是 Leader 的责任）。
4. 专家完成后，**只把最终结果**（一段文本）回传给 Leader，中间过程留在自己的上下文里。

> 这是「Context-hiding」原则：把高 token 成本的子任务关进子上下文，
> 主 Leader 的上下文窗口保持干净，能支撑更长更复杂的多轮协作。
> 对标 Qoder「各自独立的上下文工作」「能应对更多交互轮次」。

---

## 6. 可恢复性（Resumability）

落盘结构（镜像 Qoder `~/.qoder/cache/experts/<sessionId>/`）：

```
<workdir>/sessions/<sessionId>/
├── session.json              # 元数据 + 成员
├── tasks/
│   ├── 1.json
│   └── 2.json
├── inboxes/
│   ├── leader.json
│   └── <expertId>.json
└── experts/
    └── <expertId>.output     # 专家完整输出（可能很大，单独存）
```

**恢复流程**：
1. 读 `session.json` 重建成员表
2. 扫 `tasks/*.json` 重建任务列表
3. 把所有 `in_progress` 任务**降级为 `pending`**（中断的视为未完成）
4. 扫 `inboxes/*.json` 重建未读消息
5. 从 Leader 上一轮的状态继续编排循环

> 因为状态全在 JSON 里，恢复 = 重新加载文件。无内存态需要重建。

---

## 7. Leader 的行为约束（写进提示词的硬规则）

1. **开始前判断是否需要调研**：复杂/不熟悉的需求，先派一个 `researcher` 摸底。
2. **拆任务要具体到文件**：每个 coder 任务的 `prompt` 必须指明目标文件和预期改动。
3. **能并行的绝不串行**：识别独立子任务，一次性 dispatch 出去。
4. **编码后必验证**：coder 批次完成后，派 `tester` 做编译/测试验证。
5. **每次 dispatch 前用自然语言说明意图**（如"正在派遣 Alex 调研..."），让用户可见。
6. **专家汇报要吸收不要复读**：读收件箱，提炼结论回复用户，不复述专家原文。
7. **返工要果断**：用户指出方向错误，立即派专家回滚/重做，不狡辩。

---

## 8. 失败与超时处理

| 场景 | 处理 |
|------|------|
| 专家执行抛异常 | task 标 `failed`，发 `type: notification` 到 leader 收件箱，Leader 决定重试/换角色/上报 |
| 专家 LLM 调用超时 | 运行时重试 N 次（指数退避），仍失败按上条处理 |
| 专家发 `type: question` | 暂停该任务（标 `blocked`），等 Leader 下一轮答复后恢复 |
| 整个 Session 卡死 | 超时阈值（如 Leader 连续 M 轮无 dispatch 也无 finish）→ 标 `failed`，需人工介入 |

---

## 9. 最小合规检查清单（实现时对照）

实现一个运行时时，至少要满足：

- [ ] `dispatch_task` 工具按 §4.1 定义
- [ ] 同一轮多个 `dispatch_task` 用 `Promise.all` 并发（§4.2）
- [ ] 每个专家独立 LLM 会话，互不可见（§5）
- [ ] Task/Session/Inbox 按 §2 结构落盘（§6）
- [ ] `dependencies` 驱动的就绪队列（§4.3）
- [ ] 恢复时把 `in_progress` 降级为 `pending`（§6）
- [ ] 角色路由到对应提示词 + 工具裁剪（§3）
- [ ] 收件箱双向通信（§2.3）

满足以上 8 条，就是一个「对标 Experts Mode」的可复用实现。
