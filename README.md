# Expert Squad

> 一套可复用的「Leader + 多专家并行」多智能体框架，对标 Qoder 的 Experts Mode。
> 从分析 Qoder 的 `qodercli` 二进制和云端编排逻辑提炼而成。

**核心思想**：一个 Leader 调度 + 多个专家并行执行 + 角色即提示词 + 上下文隔离 + 任务可持久化可恢复。

```
用户需求
   │
   ▼
┌─────────┐  dispatch_task (一轮可多个 = 并行)
│ Leader  │ ─────────────────┬────────────────┐
└─────────┘                  ▼                ▼
   ▲  ▲              ┌──────────────┐  ┌──────────────┐
   │  │   汇报        │   Coder Lee  │  │  Coder Taylor│   ← Promise.all 并发
   │  └──────────────┤  改左面板     │  │  改右面板    │      各跑独立 LLM 上下文
   │                 └──────────────┘  └──────────────┘
   │                          │  结果落盘 + 收件箱
   └──────────────────────────┘
```

---

## 为什么是这套设计（取舍说明）

从 Qoder 得出的**两条关键洞察**，决定了框架形态：

### 洞察 1：并行 = 一次响应里多个工具调用

Qoder CLI 的并行本质不是什么复杂的调度算法，而是——**Leader 在一轮 LLM 响应里
返回 N 个 `dispatch_task` 工具调用，运行时 `Promise.all` 它们**。

所以本框架把「并行」做成了协议层规则（见规范 §4.2），而不是某个魔法函数。
你的 LLM 只要支持工具调用，就天然能并行。

### 洞察 2：角色差异 = 提示词差异

researcher 和 coder 的区别，不在代码逻辑，而在 system prompt 和工具权限。
所以本框架把角色做成**纯数据**（提示词 .md + 工具映射表），新增角色零代码改动。

### 洞察 3：状态全落盘 = 可恢复

Qoder 把 session/tasks/inboxes 全存成 JSON。好处是进程随时可重启、可审计、可断点续跑。
本框架照搬这个结构（见规范 §6），用最朴素的文件持久化，不引入数据库。

---

## 三层结构

| 层 | 内容 | 你改不改 |
|----|------|---------|
| **协议层** `protocol/` | 协调规范——消息格式、调度规则、状态机的契约 | 读，作为实现依据 |
| **资产层** `prompts/` | Leader + 5 个专家的系统提示词（可移植 markdown） | **主要改这里**，调出你想要的行为 |
| **实现层** `schemas/` + `runtime/` | TypeScript 参考实现：类型 + 编排引擎 | 参考，按需改或重写 |

> 如果你只想要提示词和协议，`protocol/` + `prompts/` 拷走即可在任何语言用。
> TypeScript 实现是「能跑起来的参考」，不是唯一答案。

---

## 快速开始

```bash
# 1. 装依赖
pnpm install   # 或 npm install

# 2. 跑 mock 演示（不需要 API key，直观看并行调度）
pnpm demo
# 输出会展示：Leader 派 researcher → 并行派 2 个 coder → 派 tester → 收尾
# 并在 sessions/ 目录生成落盘的 session.json / tasks/ / inboxes/ / experts/

# 3. 接入真实 LLM：实现 LLMClient 接口（见下方）
```

### 接入真实 LLM

框架与 provider 解耦——你只需实现 `LLMClient` 接口（`runtime/orchestrator.ts`）：

```typescript
import Anthropic from '@anthropic-ai/sdk';
import { Orchestrator, type LLMClient, type LLMRequest, type LLMResponse } from 'expert-squad';

const client = new Anthropic();

const llm: LLMClient = {
  async call(req: LLMRequest): Promise<LLMResponse> {
    const res = await client.messages.create({
      model: req.model || 'claude-sonnet-4-6',
      system: req.system,
      messages: req.messages,
      tools: req.tools,  // 把工具 schema 透传
      max_tokens: 4096,
    });
    // 把 Anthropic 响应里的 tool_use blocks 解析成 toolCalls 数组
    return parseAnthropicResponse(res); // 多个 tool_use → toolCalls（并行来源）
  },
};

const orch = await Orchestrator.create(
  { llm, execTool: yourToolExecutor, workdir: './sessions' },
  { name: '我的任务', description: '...' },
);
await orch.handleUserMessage('帮我重构 XXX 模块');
```

> **并行的关键在 `parseAnthropicResponse`**：一条 assistant 消息里可能含多个 `tool_use`，
> 全部收集进 `toolCalls` 数组，编排器就会并发执行。这是协议的核心，provider 无关。

### 实现工具执行器

专家能调的工具（read_file / write_file / run_command...）由你实现，注入 `execTool`：

```typescript
const execTool = async (tool, input) => {
  switch (tool) {
    case 'read_file': return await fs.readFile(input.path, 'utf8');
    case 'write_file': await fs.writeFile(input.path, input.content); return 'ok';
    case 'run_command':
      return exec(input.cmd).then(({stdout}) => stdout);
    // ...
  }
};
```

---

## 文件地图

```
expert-squad/
├── README.md                          ← 你在这里
├── package.json / tsconfig.json
│
├── protocol/
│   └── coordination-spec.md           ★ 协调规范（核心契约，必读）
│
├── prompts/                           ★ 提示词模板包（主要维护对象）
│   ├── leader.md                        Leader 编排器
│   ├── experts.md                       5 个专家角色（researcher/planner/coder/reviewer/tester）
│   └── template.md                      新角色创建模板
│
├── schemas/
│   └── types.ts                       Session/Task/Inbox/Role 类型 + 工具映射
│
├── runtime/                           TypeScript 参考实现
│   ├── orchestrator.ts                  ★ 编排引擎：Leader 循环 + 并行调度 + 上下文隔离 + 可恢复
│   ├── storage.ts                       JSON 持久化 + 收件箱
│   └── prompts.ts                       提示词加载器
│
└── examples/
    └── demo.ts                        Mock 演示：Leader 并行调度 3 个专家
```

---

## 如何扩展

### 新增一个专家角色

1. 复制 `prompts/template.md`，填好职责/约束/输出格式。
2. 存为 `prompts/<角色标识>.md`（或加进 `experts.md`）。
3. 在 `schemas/types.ts` 的 `Role` 联合类型 + `ROLE_TOOLS` 加一行。
4. 完成。Leader 现在可以 `dispatch_task({ role: '你的角色', ... })`。

### 改 Leader 的调度风格

Leader 的所有行为规则在 `prompts/leader.md`。想让它更激进并行 / 更保守先调研 /
强制每个 coder 任务都过 reviewer——改提示词即可，不用动代码。

### 跨语言复用

只要遵守 `coordination-spec.md` 的协议（任务对象格式、一次多委派规则、收件箱格式），
用 Python / Go / Rust 实现完全没问题。`prompts/` 目录是语言无关的，直接拷。

---

## 与 Qoder Experts Mode 的对应关系

| Qoder（云端） | 本框架（本地） | 差异 |
|---------------|---------------|------|
| Leader（云端编排） | `Orchestrator.runLeaderTurn` | 本地进程内，非云服务 |
| 命名专家（Alex/Lee） | `Member` + 名字池 | 一致 |
| tasks/N.json | `tasks/<id>.json` | 结构一致 |
| inboxes/leader.json | `inboxes/<teamId>.json` | 一致，扩展为全双工 |
| 云端多 session 并发 | `Promise.all` 进程内并发 | 粒度不同，思想一致 |
| 工程知识引擎（RepoWiki） | 不含 | 可按需接入检索 |
| Quest/Agents Window UI | 不含 | 框架只做引擎，UI 自带 |

**没做的（刻意）**：RepoWiki 代码索引、UI、云端多租户——这些是产品层，不是编排核心。
本框架聚焦「调度 + 并行 + 隔离 + 持久化」这个可复用的内核。

---

## 局限与诚实说明

1. **演示用 Mock LLM**：`demo.ts` 用 mock 模拟调度决策，真实效果取决于你接入的 LLM 质量。
   弱模型可能不会在一轮里产出多个 dispatch_task（并行能力受限）——这本质是 LLM 能力问题，不是框架问题。
2. **工具执行器需自实现**：框架定义了工具契约，但 read_file/run_command 等要你按运行环境实现。
3. **无内置 UI**：只输出控制台日志。要可视化，自己读 `sessions/` 下的 JSON 渲染。
4. **名字池简单轮转**：`assignExpert` 是朴素的循环分配，没做角色去重/负载均衡——生产环境可扩展。

---

## 设计哲学

> 渐进式改进而非一次性大改动 · 简洁优于巧妙 · 可读性第一 · 从现有代码中学习

这套框架本身也遵循这些原则：没有花哨的调度算法，没有数据库，没有重依赖。
核心就是「一次多委派 + Promise.all + JSON 落盘」——朴素，但这就是 Qoder 真正的工作方式。

---

## License

MIT
