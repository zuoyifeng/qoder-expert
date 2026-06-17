/**
 * 可运行示例：用 Mock LLM 演示 Leader 并行调度
 *
 * 运行：pnpm tsx examples/demo.ts
 *
 * 这个示例不需要真实 API key——用 mock LLM 模拟 Leader 的 dispatch 决策
 * 和专家的执行，让你直观看到「一次多委派 → Promise.all 并行」的核心机制。
 *
 * 场景：用户要"重写设备态势页面的左右面板"，
 * Leader 先派 Researcher 调研，再并行派 2 个 Coder。
 */

import { Orchestrator, type LLMClient, type LLMRequest, type LLMResponse, type ToolExecutor } from '../runtime/orchestrator.js';
import * as path from 'node:path';

// ─────────────────────────────────────────────────────────────
// Mock LLM：模拟 Leader 的调度决策和专家的执行
// ─────────────────────────────────────────────────────────────

class MockLLM implements LLMClient {
  /** Leader 阶段计数器：0=调研 1=并行编码 2=验证 3=收尾。确定性，避免内容判断碰撞 */
  private leaderStage = 0;

  async call(req: LLMRequest): Promise<LLMResponse> {
    const isLeader = req.tools?.some((t) => t.name === 'dispatch_task') ?? false;
    if (isLeader) return this.leaderResponse();
    // 专家：直接返回"完成"，不做真实工具调用
    return {
      text: '已完成任务。改动摘要：按指令修改了目标文件，编译通过，无副作用。',
      toolCalls: [],
      finish: false,
    };
  }

  /** 模拟 Leader 四阶段调度：调研 → 并行编码 → 验证 → 收尾 */
  private leaderResponse(): LLMResponse {
    switch (this.leaderStage++) {
      case 0: // 用户刚提需求 → 先派 researcher
        return {
          text: '需求涉及现有页面改造，我先派 Researcher Alex 调研现有结构，再制定方案。',
          toolCalls: [{
            tool: 'dispatch_task',
            input: { role: 'researcher', subject: '调研设备态势页面结构', prompt: '调研 LeftPanel.vue 和 RightPanel.vue 的现有实现。用中文回复。' },
          }],
          finish: false,
        };
      case 1: // 调研完成 → 并行派 2 个 coder（★ 核心：一次响应两个 dispatch_task ★）
        return {
          text: '调研完成。现在并行派遣 Coding Lee 和 Coding Taylor，分别重写左右面板。',
          toolCalls: [
            { tool: 'dispatch_task', input: { role: 'coder', subject: '重写左面板为设备综合统计', prompt: '重写 LeftPanel.vue：顶部仪表盘显示设备总数 1144。用中文回复。' } },
            { tool: 'dispatch_task', input: { role: 'coder', subject: '重写右面板为离线告警统计', prompt: '重写 RightPanel.vue：离线设备告警列表，支持滚动。用中文回复。' } },
          ],
          finish: false,
        };
      case 2: // 编码完成 → 派 tester 验证
        return {
          text: '两个面板都改完了。派 Tester 验证编译。',
          toolCalls: [{ tool: 'dispatch_task', input: { role: 'tester', subject: '编译验证', prompt: '跑 npm run build 验证编译通过。用中文回复。' } }],
          finish: false,
        };
      default: // 验证完成 → 收尾
        return {
          text: '验证通过。所有任务完成。',
          toolCalls: [{ tool: 'finish', input: { summary: '左右面板重写完成并通过编译验证。' } }],
          finish: true,
        };
    }
  }
}

// ─────────────────────────────────────────────────────────────
// Mock 工具执行器：真实环境里实现这些（read_file/write_file/run_command...）
// ─────────────────────────────────────────────────────────────

const mockExec: ToolExecutor = async (tool, input) => {
  return `[mock ${tool}] 已执行，参数: ${JSON.stringify(input).slice(0, 80)}`;
};

// ─────────────────────────────────────────────────────────────
// 运行
// ─────────────────────────────────────────────────────────────

async function main() {
  const workdir = path.resolve(process.cwd(), 'sessions');

  const orch = await Orchestrator.create(
    { llm: new MockLLM(), execTool: mockExec, workdir },
    { name: '设备态势页面重写', description: '演示并行调度' },
  );

  console.log(`\n=== Session 创建: ${orch.sessionId} ===\n`);
  console.log('用户：帮我重写设备态势页面的左右面板\n');

  await orch.handleUserMessage('帮我重写设备态势页面的左右面板');

  console.log('\n=== 编排结束 ===\n');
  console.log('查看 sessions/ 目录可看到落盘的 session.json / tasks/ / inboxes/ / experts/');
}

main().catch(console.error);
