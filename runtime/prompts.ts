/**
 * 提示词加载器：从 prompts/*.md 读取角色系统提示词。
 *
 * 让提示词保持为可移植的 markdown 文件（而非硬编码字符串），
 * 便于非程序员维护、版本管理、跨语言复用。
 *
 * experts.md 里含多个角色，按 "## 角色 N：xxx（标识）" 分段解析。
 */

import { promises as fs } from 'node:fs';
import * as path from 'node:path';
import type { Role } from '../schemas/types.js';

const PROMPTS_DIR = path.resolve(process.cwd(), 'prompts');

const ROLE_FILE: Partial<Record<Role, string>> = {
  leader: 'leader.md',
  // 其余角色都在 experts.md，按标题解析
  researcher: 'experts.md',
  planner: 'experts.md',
  coder: 'experts.md',
  reviewer: 'experts.md',
  tester: 'experts.md',
};

/** 加载某角色的系统提示词（已剥离 markdown 元信息，返回纯正文） */
export async function loadPrompt(role: Role): Promise<string> {
  const file = ROLE_FILE[role];
  if (!file) throw new Error(`未知角色: ${role}`);
  const raw = await fs.readFile(path.join(PROMPTS_DIR, file), 'utf8');

  if (file === 'leader.md') {
    return stripFrontMatter(raw);
  }

  // experts.md：按 "## 角色 N：Name（标识）— xxx" 切分，取目标段
  return extractSection(raw, role);
}

/** 去掉文件顶部的引用块（> ...）和一级标题，保留正文 */
function stripFrontMatter(md: string): string {
  const lines = md.split('\n');
  // 跳过开头的 > 引用块和 # 标题，从第一个 --- 或正文开始
  let start = 0;
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].startsWith('## ')) { start = i; break; }
  }
  return lines.slice(start).join('\n').trim();
}

/** 从 experts.md 提取指定角色的段落 */
function extractSection(md: string, role: Role): string {
  // 匹配形如 "## 角色 3：Coder（编码工程师）— 唯一写代码的角色"
  // 角色标识（小写）紧跟在「角色 N：」之后、中英文括号之前
  const rolePattern = new RegExp(
    `## 角色 \\d+：${role}[（(]`,
    'i',
  );
  const match = md.match(rolePattern);
  if (!match || match.index === undefined) {
    throw new Error(`experts.md 中未找到角色 ${role} 的段落`);
  }

  // 从该标题截取到下一个 "## 角色" 或文件末尾
  const startIdx = match.index;
  const rest = md.slice(startIdx);
  const nextSection = rest.slice(1).search(/^## 角色 \d+/m);
  const section = nextSection === -1 ? rest : rest.slice(0, nextSection + 1);
  return section.trim();
}
