/**
 * 存储层：JSON 文件持久化 + 收件箱
 *
 * 落盘结构（镜像 Qoder ~/.qoder/cache/experts/<sessionId>/）：
 *   <workdir>/sessions/<sessionId>/
 *     ├── session.json
 *     ├── tasks/<id>.json
 *     ├── inboxes/<teamId>.json
 *     └── experts/<teamId>.output
 *
 * 设计要点：纯函数式风格，每次操作都落盘，状态全在文件里 → 进程可随时重启恢复。
 * 不在内存缓存可变状态，避免「内存态与磁盘态不一致」的坑。
 */

import { promises as fs } from 'node:fs';
import * as path from 'node:path';
import type { Session, Task, Inbox, InboxMessage } from '../schemas/types.js';

export class Storage {
  /** 单个 session 的根目录 */
  private readonly sessionDir: string;

  constructor(
    /** 工作根目录，默认 ./sessions */
    private readonly workdir: string = path.resolve(process.cwd(), 'sessions'),
    private readonly sessionId: string,
  ) {
    this.sessionDir = path.join(workdir, sessionId);
  }

  // ─────────────────────────────────────────────────────────────
  // 初始化（幂等）
  // ─────────────────────────────────────────────────────────────

  /** 确保目录结构存在。Session 首次创建或恢复时调用。 */
  async ensure(): Promise<void> {
    await fs.mkdir(path.join(this.sessionDir, 'tasks'), { recursive: true });
    await fs.mkdir(path.join(this.sessionDir, 'inboxes'), { recursive: true });
    await fs.mkdir(path.join(this.sessionDir, 'experts'), { recursive: true });
  }

  // ─────────────────────────────────────────────────────────────
  // Session 元数据
  // ─────────────────────────────────────────────────────────────

  async loadSession(): Promise<Session | null> {
    const file = path.join(this.sessionDir, 'session.json');
    try {
      const raw = await fs.readFile(file, 'utf8');
      return JSON.parse(raw) as Session;
    } catch (err: any) {
      if (err.code === 'ENOENT') return null;
      throw err;
    }
  }

  async saveSession(session: Session): Promise<void> {
    const next: Session = { ...session, updatedAt: now() };
    await this.ensure();
    await fs.writeFile(
      path.join(this.sessionDir, 'session.json'),
      JSON.stringify(next, null, 2),
      'utf8',
    );
  }

  // ─────────────────────────────────────────────────────────────
  // 任务
  // ─────────────────────────────────────────────────────────────

  /** 加载全部任务，返回 id → task 的映射 */
  async loadTasks(): Promise<Map<string, Task>> {
    const dir = path.join(this.sessionDir, 'tasks');
    const map = new Map<string, Task>();
    try {
      const files = await fs.readdir(dir);
      for (const f of files.filter((x) => x.endsWith('.json'))) {
        const raw = await fs.readFile(path.join(dir, f), 'utf8');
        const task = JSON.parse(raw) as Task;
        map.set(task.id, task);
      }
    } catch (err: any) {
      if (err.code !== 'ENOENT') throw err;
    }
    return map;
  }

  async saveTask(task: Task): Promise<void> {
    await fs.mkdir(path.join(this.sessionDir, 'tasks'), { recursive: true });
    await fs.writeFile(
      path.join(this.sessionDir, 'tasks', `${task.id}.json`),
      JSON.stringify({ ...task, updatedAt: now() }, null, 2),
      'utf8',
    );
  }

  // ─────────────────────────────────────────────────────────────
  // 收件箱
  // ─────────────────────────────────────────────────────────────

  async loadInbox(teamId: string): Promise<Inbox> {
    const file = path.join(this.sessionDir, 'inboxes', `${teamId}.json`);
    try {
      const raw = await fs.readFile(file, 'utf8');
      return JSON.parse(raw) as Inbox;
    } catch (err: any) {
      if (err.code === 'ENOENT') return { teamId, messages: [] };
      throw err;
    }
  }

  /** 向某成员的收件箱追加一条消息（返回写入后的完整 inbox） */
  async pushMessage(to: string, msg: Omit<InboxMessage, 'messageId' | 'read' | 'timestamp'>): Promise<Inbox> {
    await fs.mkdir(path.join(this.sessionDir, 'inboxes'), { recursive: true });
    const inbox = await this.loadInbox(to);
    const full: InboxMessage = {
      ...msg,
      messageId: cryptoRandom(),
      read: false,
      timestamp: now(),
    };
    inbox.messages.push(full);
    await fs.writeFile(
      path.join(this.sessionDir, 'inboxes', `${to}.json`),
      JSON.stringify(inbox, null, 2),
      'utf8',
    );
    return inbox;
  }

  /** 标记某成员收件箱里指定消息为已读 */
  async markRead(teamId: string, messageIds: string[]): Promise<void> {
    const inbox = await this.loadInbox(teamId);
    const set = new Set(messageIds);
    inbox.messages.forEach((m) => {
      if (set.has(m.messageId)) m.read = true;
    });
    await fs.writeFile(
      path.join(this.sessionDir, 'inboxes', `${teamId}.json`),
      JSON.stringify(inbox, null, 2),
      'utf8',
    );
  }

  // ─────────────────────────────────────────────────────────────
  // 专家完整输出（可能很大，单独存）
  // ─────────────────────────────────────────────────────────────

  async saveExpertOutput(expertId: string, output: string): Promise<void> {
    await fs.mkdir(path.join(this.sessionDir, 'experts'), { recursive: true });
    await fs.writeFile(
      path.join(this.sessionDir, 'experts', `${expertId}.output`),
      output,
      'utf8',
    );
  }

  async loadExpertOutput(expertId: string): Promise<string | null> {
    try {
      return await fs.readFile(
        path.join(this.sessionDir, 'experts', `${expertId}.output`),
        'utf8',
      );
    } catch (err: any) {
      if (err.code === 'ENOENT') return null;
      throw err;
    }
  }
}

// ─────────────────────────────────────────────────────────────
// 辅助：时间戳与随机 id
// ─────────────────────────────────────────────────────────────

/** ISO8601 时间戳（含时区） */
export function now(): string {
  return new Date().toISOString();
}

/** 简单随机 id（生产环境建议换 uuid） */
export function cryptoRandom(): string {
  return Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
}
