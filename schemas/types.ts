/**
 * Expert Squad 数据结构定义
 *
 * 与协调规范（protocol/coordination-spec.md §2）一一对应。
 * 所有结构可安全 JSON 序列化——这是「可恢复」的基础：状态全在 JSON 文件里，
 * 进程重启 = 重新加载文件，无内存态需要重建。
 *
 * 对标 Qoder 的 ~/.qoder/cache/experts/<sessionId>/ 结构。
 */

/** 专家角色类型。新增角色见 prompts/template.md。 */
export type Role =
  | 'leader'
  | 'researcher'
  | 'planner'
  | 'coder'
  | 'reviewer'
  | 'tester';

/** Session 生命周期状态 */
export type SessionStatus = 'active' | 'paused' | 'completed' | 'failed';

/** 任务状态 */
export type TaskStatus =
  | 'pending'       // 已创建，等待依赖满足或调度
  | 'in_progress'   // 正在由专家执行
  | 'completed'     // 成功完成
  | 'failed'        // 执行失败
  | 'blocked';      // 专家发起了 question，等待 Leader 答复

/** 收件箱消息类型 */
export type MessageType =
  | 'notification'  // 单向通知（如专家完成、异常）
  | 'result'        // 任务结果汇报
  | 'question'      // 专家反向询问 Leader
  | 'handoff';      // 工作交接（如把任务转给另一角色）

/**
 * 团队成员。Leader 固定存在；专家在被首次派遣时动态加入 members。
 */
export interface Member {
  /** 成员标识，Leader 为 'leader'，专家为短 id 或人名小写（如 'alex'） */
  teamId: string;
  /** 显示名（人名，如 'Alex'） */
  name: string;
  role: Role;
  /** 使用的模型，空表示用默认 */
  model?: string;
}

/**
 * Session 元数据 → 落盘为 session.json
 */
export interface Session {
  sessionId: string;
  name: string;
  description: string;
  version: string;
  status: SessionStatus;
  members: Member[];
  createdAt: string;
  updatedAt: string;
}

/**
 * 任务对象 → 落盘为 tasks/<id>.json
 * 任务是 Leader 分配给专家的最小工作单元。
 */
export interface Task {
  id: string;
  sessionId: string;
  /** 简短标题（≤40 字），用于展示 */
  subject: string;
  /** 详细需求描述 */
  description: string;
  status: TaskStatus;
  /** 执行专家的 teamId；未分配时为 null */
  owner: string | null;
  /** 角色类型，决定加载哪套提示词 + 工具集 */
  agentRole: Role;
  /** 依赖的其他 task id。无依赖 = 可立即并行执行 */
  dependencies: string[];
  /** 完成后的输出摘要；完整输出存 experts/<owner>.output */
  result: string;
  /** 进行中展示文案 */
  activeForm: string;
  createdAt: string;
  updatedAt: string;
}

/**
 * 收件箱消息
 */
export interface InboxMessage {
  messageId: string;
  from: string;        // 发送者 teamId（'user' 表示来自用户）
  to: string;          // 接收者 teamId
  type: MessageType;
  /** 一句话摘要，Leader 扫读用 */
  summary: string;
  /** 完整正文 */
  text: string;
  /** 关联的任务 id（可选） */
  taskId?: string;
  read: boolean;
  timestamp: string;
}

/**
 * 收件箱 → 落盘为 inboxes/<teamId>.json
 * 每个成员各一个，全双工异步通信。
 */
export interface Inbox {
  teamId: string;
  messages: InboxMessage[];
}

/**
 * dispatch_task 工具的入参（Leader 调用）。
 * 对标协调规范 §4.1。
 */
export interface DispatchInput {
  role: Role;
  subject: string;
  prompt: string;
  expertName?: string;
  dependsOn?: string[];
}

/**
 * 专家执行结果。runExpert 的返回值，回填到 task.result 并发消息给 Leader。
 */
export interface ExpertResult {
  taskId: string;
  expertId: string;
  success: boolean;
  /** 结果正文或错误说明 */
  output: string;
  /** 若专家需要反问 Leader（type: question），填这里，任务标 blocked */
  question?: string;
}

/**
 * 角色能力映射：决定每个角色能用哪些工具。
 * 最小权限原则——researcher 没有 write，从提示词和工具两层兜底。
 * 运行时按此裁剪传给 LLM 的工具列表。
 */
export type ToolName =
  | 'read_file' | 'write_file' | 'edit_file' | 'list_dir'
  | 'grep' | 'glob'
  | 'run_command'
  | 'git_diff' | 'git_log'
  | 'web_search' | 'web_fetch'
  | 'ask_leader';  // 专家反向询问 Leader

export const ROLE_TOOLS: Record<Exclude<Role, 'leader'>, ToolName[]> = {
  researcher: ['read_file', 'list_dir', 'grep', 'glob', 'web_search', 'web_fetch', 'ask_leader'],
  planner:    ['read_file', 'list_dir', 'grep', 'glob', 'write_file', 'edit_file', 'ask_leader'],
  coder:      ['read_file', 'write_file', 'edit_file', 'list_dir', 'grep', 'glob', 'run_command', 'ask_leader'],
  reviewer:   ['read_file', 'list_dir', 'grep', 'glob', 'git_diff', 'git_log', 'ask_leader'],
  tester:     ['read_file', 'list_dir', 'grep', 'glob', 'run_command', 'ask_leader'],
};

/** 工具调用结构（LLM 返回的 tool_use 标准化） */
export interface ToolCall {
  tool: ToolName | 'dispatch_task' | 'finish';
  input: Record<string, unknown>;
}
