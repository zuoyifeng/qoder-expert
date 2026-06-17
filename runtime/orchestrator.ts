/**
 * 编排器：Leader 循环 + 并行调度 + 上下文隔离 + 可恢复
 *
 * 这是整个框架的「引擎」。核心机制（对标协调规范 §4）：
 *
 *   1. Leader 调用 LLM → 解析响应里的 dispatch_task 工具调用（可能 0~N 个）
 *   2. 多个 dispatch → 创建多个 Task（落盘）
 *   3. 无依赖的任务 → Promise.all 并发执行（★ 并行的本质 ★）
 *   4. 每个专家 = 独立 LLM 会话（上下文隔离）
 *   5. 专家完成 → 结果写入 task + 发消息到 leader 收件箱
 *   6. Leader 下一轮读收件箱 → 继续，直到调用 finish
 *
 * LLM 客户端通过接口注入，provider 无关（Anthropic / OpenAI / 通义 任选）。
 */

import { Storage, now, cryptoRandom } from './storage.js';
import { loadPrompt } from './prompts.js';
import {
  type Session, type Task, type Member, type Role,
  type DispatchInput, type ExpertResult, type ToolCall,
  type ToolName, ROLE_TOOLS,
} from '../schemas/types.js';

// ─────────────────────────────────────────────────────────────
// LLM 抽象：provider 无关
// ─────────────────────────────────────────────────────────────

/** LLM 单次调用的入参 */
export interface LLMRequest {
  system: string;
  messages: Array<{ role: 'user' | 'assistant'; content: string }>;
  tools?: Array<{ name: string; description: string; input_schema: object }>;
  /** 该会话使用的模型，空用默认 */
  model?: string;
}

/** LLM 返回：文本 + 工具调用（工具调用可多个 → 这就是并行的来源） */
export interface LLMResponse {
  text: string;
  toolCalls: ToolCall[];
  /** 是否调用了 finish（仅 Leader 用） */
  finish: boolean;
}

/** 实现这个接口接入你的 LLM provider（Anthropic/OpenAI/通义...） */
export interface LLMClient {
  call(req: LLMRequest): Promise<LLMResponse>;
}

// ─────────────────────────────────────────────────────────────
// 工具实现注入：专家能调的实际工具
// ─────────────────────────────────────────────────────────────

/**
 * 工具执行器接口。每个 ToolName 对应一个实现（读文件/写文件/跑命令...）。
 * 运行时按 ROLE_TOOLS 裁剪后注入给专家。这里只定义契约，实现由使用者提供。
 */
export type ToolExecutor = (tool: ToolName, input: Record<string, unknown>) => Promise<string>;

// ─────────────────────────────────────────────────────────────
// dispatch_task / finish 工具定义（给 Leader 用）
// ─────────────────────────────────────────────────────────────

export const LEADER_TOOLS = [
  {
    name: 'dispatch_task',
    description: '派遣一个专家执行任务。要在同一轮并行派多个专家，就在本次响应里多次调用本工具。',
    input_schema: {
      type: 'object',
      properties: {
        role: { type: 'string', enum: ['researcher', 'planner', 'coder', 'reviewer', 'tester'] },
        subject: { type: 'string', description: '任务标题（≤40字）' },
        prompt: { type: 'string', description: '给专家的完整自包含指令' },
        expertName: { type: 'string', description: '可选：指定专家人名' },
        dependsOn: { type: 'array', items: { type: 'string' }, description: '依赖的 taskId 列表' },
      },
      required: ['role', 'subject', 'prompt'],
    },
  },
  {
    name: 'finish',
    description: '所有任务完成且通过验证后调用，结束本次编排。',
    input_schema: { type: 'object', properties: { summary: { type: 'string' } }, required: ['summary'] },
  },
];

// ─────────────────────────────────────────────────────────────
// 编排器
// ─────────────────────────────────────────────────────────────

export class Orchestrator {
  private storage: Storage;
  private session!: Session;

  constructor(
    private readonly llm: LLMClient,
    private readonly execTool: ToolExecutor,
    private readonly workdir: string,
    sessionId: string,
  ) {
    this.storage = new Storage(workdir, sessionId);
  }

  // ─── 生命周期 ───────────────────────────────────────────────

  /** 新建 session */
  static async create(
    deps: { llm: LLMClient; execTool: ToolExecutor; workdir: string },
    opts: { name: string; description: string; model?: string },
  ): Promise<Orchestrator> {
    const sessionId = cryptoRandom();
    const orch = new Orchestrator(deps.llm, deps.execTool, deps.workdir, sessionId);
    await orch.storage.ensure();
    orch.session = {
      sessionId,
      name: opts.name,
      description: opts.description,
      version: 'v1',
      status: 'active',
      members: [{ teamId: 'leader', name: 'Leader', role: 'leader', model: opts.model ?? '' }],
      createdAt: now(),
      updatedAt: now(),
    };
    await orch.storage.saveSession(orch.session);
    return orch;
  }

  /** 当前 session id（便于外部读取/展示） */
  get sessionId(): string {
    return this.session.sessionId;
  }

  /** 从磁盘恢复（可恢复性，见规范 §6） */
  static async resume(
    deps: { llm: LLMClient; execTool: ToolExecutor; workdir: string },
    sessionId: string,
  ): Promise<Orchestrator> {
    const orch = new Orchestrator(deps.llm, deps.execTool, deps.workdir, sessionId);
    const session = await orch.storage.loadSession();
    if (!session) throw new Error(`session ${sessionId} 不存在`);
    orch.session = session;

    // ★ 恢复关键：把中断的 in_progress 任务降级为 pending（视为未完成）
    const tasks = await orch.storage.loadTasks();
    let dirty = false;
    for (const t of tasks.values()) {
      if (t.status === 'in_progress') {
        t.status = 'pending';
        await orch.storage.saveTask(t);
        dirty = true;
      }
    }
    if (dirty) console.error(`[resume] 已将 ${sessionId} 的中断任务重置为 pending`);
    return orch;
  }

  // ─── 主入口：处理用户消息，跑到 Leader 收尾或无新任务 ──────

  async handleUserMessage(text: string): Promise<void> {
    // 1. 用户消息进 leader 收件箱
    await this.storage.pushMessage('leader', {
      from: 'user', to: 'leader', type: 'notification',
      summary: '用户消息', text,
    });

    // 2. 编排循环
    await this.runLoop();
  }

  /** 持续运行 Leader 轮次 + 就绪任务，直到 Leader 调 finish 或无新进展 */
  private async runLoop(): Promise<void> {
    const MAX_TURNS = 30; // 防止无限循环
    for (let turn = 0; turn < MAX_TURNS; turn++) {
      // 先把就绪的任务跑完（可能产生新的收件箱消息）
      await this.runReadyTasks();

      // 再让 Leader 处理收件箱、决定下一步
      const finished = await this.runLeaderTurn();
      if (finished) break;

      // 若 Leader 没派新任务、也没就绪任务、收件箱也无未读 → 卡住，退出
      const tasks = await this.storage.loadTasks();
      const hasPending = [...tasks.values()].some((t) => t.status === 'pending');
      const inbox = await this.storage.loadInbox('leader');
      const hasUnread = inbox.messages.some((m) => !m.read);
      if (!hasPending && !hasUnread) break;
    }
  }

  // ─── Leader 一轮 ────────────────────────────────────────────

  private async runLeaderTurn(): Promise<boolean> {
    const tasks = await this.storage.loadTasks();
    const inbox = await this.storage.loadInbox('leader');
    const unread = inbox.messages.filter((m) => !m.read);

    // 构造 Leader 上下文：提示词 + 收件箱未读 + 任务状态快照
    const system = await loadPrompt('leader');
    const context = this.buildLeaderContext(unread, [...tasks.values()]);

    const resp = await this.llm.call({
      system, model: this.leaderModel(),
      messages: [{ role: 'user', content: context }],
      tools: LEADER_TOOLS,
    });

    // 标记已读
    if (unread.length) {
      await this.storage.markRead('leader', unread.map((m) => m.messageId));
    }

    // 若 Leader 决定收尾
    if (resp.finish) {
      this.session.status = 'completed';
      await this.storage.saveSession(this.session);
      return true;
    }

    // ★ 处理 dispatch_task 调用（一轮可能多个 → 全部创建为任务）★
    const dispatches = resp.toolCalls
      .filter((t) => t.tool === 'dispatch_task') as unknown as Array<{
        tool: 'dispatch_task'; input: DispatchInput;
      }>;

    for (const d of dispatches) {
      await this.createTaskFromDispatch(d.input);
    }

    // Leader 的文本（意图说明）打印给用户看
    if (resp.text.trim()) {
      console.log(`\n[Leader] ${resp.text.trim()}\n`);
    }

    return false;
  }

  // ─── 就绪队列：跑所有依赖满足的 pending 任务 ────────────────

  private async runReadyTasks(): Promise<void> {
    // 循环扫描，直到没有新的就绪任务（一个完成可能解锁下游）
    for (;;) {
      const tasks = await this.storage.loadTasks();
      const ready = [...tasks.values()].filter((t) => this.isReady(t, tasks));
      if (ready.length === 0) break;

      // ★ 并行执行所有就绪任务（无依赖者并发）★
      await Promise.all(ready.map((t) => this.runExpert(t)));
    }
  }

  /** 任务就绪 = pending 且所有依赖已完成 */
  private isReady(task: Task, all: Map<string, Task>): boolean {
    if (task.status !== 'pending') return false;
    return task.dependencies.every((depId) => all.get(depId)?.status === 'completed');
  }

  // ─── 单个专家执行（独立上下文）──────────────────────────────

  private async runExpert(task: Task): Promise<void> {
    // 标记进行中 + 分配 owner
    task.status = 'in_progress';
    const expertId = task.owner ?? this.assignExpert(task);
    task.owner = expertId;
    await this.storage.saveTask(task);

    try {
      // ★ 独立 LLM 会话：加载角色提示词 + 裁剪工具 + 独立消息历史 ★
      const system = await loadPrompt(task.agentRole);
      if (task.agentRole === 'leader') {
        throw new Error('Leader 不应作为专家执行任务（角色错配）');
      }
      const allowedTools = ROLE_TOOLS[task.agentRole];
      const tools = allowedTools.map((name: ToolName) => ({
        name, description: `工具: ${name}`,
        input_schema: { type: 'object', properties: {} },
      }));

      // 专家在自己的上下文里跑到完成（可能多轮工具调用）
      const output = await this.runExpertToCompletion(task, system, tools);

      task.status = 'completed';
      task.result = output.slice(0, 500); // 摘要存 task，完整存文件
      await this.storage.saveTask(task);
      await this.storage.saveExpertOutput(expertId, output);

      // 汇报到 leader 收件箱
      await this.storage.pushMessage('leader', {
        from: expertId, to: 'leader', type: 'result',
        summary: `${task.subject} 完成`, text: output, taskId: task.id,
      });
    } catch (err: any) {
      task.status = 'failed';
      task.result = `ERROR: ${err.message}`;
      await this.storage.saveTask(task);
      await this.storage.pushMessage('leader', {
        from: expertId, to: 'leader', type: 'notification',
        summary: `${task.subject} 失败`, text: err.message, taskId: task.id,
      });
    }
  }

  /** 专家多轮循环：调用工具直到不再产出工具调用 */
  private async runExpertToCompletion(
    task: Task, system: string, tools: object[],
  ): Promise<string> {
    const messages: Array<{ role: 'user' | 'assistant'; content: string }> = [
      { role: 'user', content: task.description },
    ];

    for (let step = 0; step < 20; step++) {
      const resp = await this.llm.call({ system, messages, tools: tools as any });

      // 无工具调用 → 专家的最终文本回复
      if (resp.toolCalls.length === 0) {
        return resp.text;
      }

      // 执行工具，把结果喂回
      messages.push({ role: 'assistant', content: resp.text });
      for (const call of resp.toolCalls) {
        if (call.tool === 'ask_leader') {
          // 专家反问 → 任务标 blocked，等 Leader 下一轮答复
          task.status = 'blocked';
          await this.storage.saveTask(task);
          await this.storage.pushMessage('leader', {
            from: task.owner!, to: 'leader', type: 'question',
            summary: `${task.subject} 需要澄清`, text: String(call.input.question ?? ''),
            taskId: task.id,
          });
          return `[blocked] 专家提问：${call.input.question}`;
        }
        const result = await this.execTool(call.tool as ToolName, call.input);
        messages.push({ role: 'user', content: `[tool ${call.tool} result]\n${result}` });
      }
    }
    return '[达到最大步数，强制结束]';
  }

  // ─── 辅助 ───────────────────────────────────────────────────

  private async createTaskFromDispatch(input: DispatchInput): Promise<Task> {
    const id = String((await this.storage.loadTasks()).size + 1);
    const expertId = input.expertName?.toLowerCase() ?? this.assignExpert({ agentRole: input.role } as Task);

    // 注册成员（首次派遣时加入）
    if (!this.session.members.some((m) => m.teamId === expertId)) {
      const member: Member = {
        teamId: expertId,
        name: input.expertName ?? expertId,
        role: input.role,
      };
      this.session.members.push(member);
      await this.storage.saveSession(this.session);
    }

    const task: Task = {
      id, sessionId: this.session.sessionId,
      subject: input.subject, description: input.prompt,
      status: 'pending', owner: expertId, agentRole: input.role,
      dependencies: input.dependsOn ?? [],
      result: '', activeForm: input.subject,
      createdAt: now(), updatedAt: now(),
    };
    await this.storage.saveTask(task);
    return task;
  }

  /** 给任务分配一个专家人名（简单轮转，可扩展为按角色维护名字池） */
  private namePool = ['Alex', 'Lee', 'Taylor', 'Jimmy', 'Jay', 'Robin', 'Felix', 'Chris', 'Ben'];
  private assignExpert(task: Task): string {
    const name = this.namePool[this.nameCounter++ % this.namePool.length];
    return name.toLowerCase();
  }
  private nameCounter = 0;

  private leaderModel(): string {
    return this.session.members.find((m) => m.role === 'leader')?.model || '';
  }

  /** 拼装 Leader 的上下文：收件箱未读 + 任务状态表 */
  private buildLeaderContext(unread: any[], tasks: Task[]): string {
    const inboxBlock = unread.length
      ? unread.map((m) => `[来自 ${m.from}] ${m.summary}\n${m.text}`).join('\n---\n')
      : '（收件箱为空）';

    const taskBlock = tasks.length
      ? tasks.map((t) => `- [${t.status}] #${t.id} (${t.agentRole}/${t.owner ?? '?'}) ${t.subject}`).join('\n')
      : '（暂无任务）';

    return [
      '## 收件箱（未读）',
      inboxBlock,
      '',
      '## 任务状态快照',
      taskBlock,
      '',
      '请根据以上信息决定下一步：派新专家、等结果、还是收尾。记得先向用户说明你的意图。',
    ].join('\n');
  }
}

// 导出便捷类型
export type { ExpertResult, Session, Task };
