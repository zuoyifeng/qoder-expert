"""Mock 演示：无需 API key，验证 Leader 并行调度 + 真实工具执行器

运行: python examples/demo_mock.py

演示点：
  1. Leader 四阶段调度：researcher → 并行 2 个 coder → tester → finish
  2. asyncio.gather 并行（两个 coder 同时跑）
  3. ★ 真实工具执行器：coder 用 write_file 真的写了文件，tester 用 run_command 验证 ★
  4. 落盘：sessions/<id>/ 下生成 session.json / tasks/ / inboxes/ / experts/

这是端到端验证——除了 LLM 是假的，其余（调度/并行/工具/持久化）都是真的。
"""

import asyncio
import sys
from pathlib import Path

# 让 examples 能 import 包
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from expert_squad.llm import LLMClient, LLMRequest  # noqa: E402
from expert_squad.orchestrator import Orchestrator  # noqa: E402
from expert_squad.types import LLMResponse, ToolCall  # noqa: E402


class MockLLM(LLMClient):
    """模拟 Leader 调度 + 专家执行。专家会真的调一次工具证明工具链通。"""

    def __init__(self) -> None:
        self.leader_stage = 0  # Leader 阶段计数器（确定性，避免内容判断碰撞）
        self._expert_call_counts: dict[int, int] = {}  # task id -> 该专家调用次数

    async def call(self, req: LLMRequest) -> LLMResponse:
        is_leader = any(t.name == "dispatch_task" for t in req.tools)
        if is_leader:
            return self._leader_response()
        return await self._expert_response(req)

    # ─── Leader：四阶段调度 ───────────────────────────────

    def _leader_response(self) -> LLMResponse:
        stage = self.leader_stage
        self.leader_stage += 1
        if stage == 0:  # 先调研
            return LLMResponse(
                text="需求涉及现有页面，先派 Researcher Alex 调研。",
                tool_calls=[ToolCall(tool="dispatch_task", input={
                    "role": "researcher", "subject": "调研现有结构",
                    "prompt": "调研当前页面结构。用中文回复。",
                })],
            )
        if stage == 1:  # ★ 并行派 2 个 coder（一次响应两个 dispatch_task）★
            return LLMResponse(
                text="调研完成。并行派遣 Coding Lee 和 Coding Taylor 重写左右面板。",
                tool_calls=[
                    ToolCall(tool="dispatch_task", input={
                        "role": "coder", "subject": "写左面板文件",
                        "prompt": "用 write_file 创建 src/LeftPanel.vue，内容为 '<template>左面板</template>'。用中文回复。",
                    }),
                    ToolCall(tool="dispatch_task", input={
                        "role": "coder", "subject": "写右面板文件",
                        "prompt": "用 write_file 创建 src/RightPanel.vue，内容为 '<template>右面板</template>'。用中文回复。",
                    }),
                ],
            )
        if stage == 2:  # 派 tester 验证
            return LLMResponse(
                text="两个面板都写完了。派 Tester 用 run_command 列出文件验证。",
                tool_calls=[ToolCall(tool="dispatch_task", input={
                    "role": "tester", "subject": "验证文件已生成",
                    "prompt": "用 run_command 执行 'ls src/' 确认 LeftPanel.vue 和 RightPanel.vue 都在。用中文回复。",
                })],
            )
        # 收尾
        return LLMResponse(
            text="验证通过，所有任务完成。",
            tool_calls=[ToolCall(tool="finish", input={"summary": "左右面板已生成并验证。"})],
            finish=True,
        )

    # ─── 专家：第一次调工具，第二次给结论 ─────────────────

    async def _expert_response(self, req: LLMRequest) -> LLMResponse:
        # 用消息历史长度区分第几次调用
        turns = len(req.messages)
        if turns <= 1:
            # 第一次：根据 prompt 里的指令，发起一次真实工具调用
            return self._first_tool_call(req)
        # 第二次（拿到工具结果后）：给最终结论
        return LLMResponse(text="已完成。文件已按指令生成/验证，无副作用。")

    def _first_tool_call(self, req: LLMRequest) -> LLMResponse:
        prompt = req.messages[0]["content"] if req.messages else ""
        if "write_file" in prompt and "LeftPanel" in prompt:
            return LLMResponse(text="开始创建左面板文件。", tool_calls=[
                ToolCall(tool="write_file", input={
                    "path": "src/LeftPanel.vue", "content": "<template>左面板</template>",
                })])
        if "write_file" in prompt and "RightPanel" in prompt:
            return LLMResponse(text="开始创建右面板文件。", tool_calls=[
                ToolCall(tool="write_file", input={
                    "path": "src/RightPanel.vue", "content": "<template>右面板</template>",
                })])
        if "ls src/" in prompt:
            return LLMResponse(text="列出文件验证。", tool_calls=[
                ToolCall(tool="run_command", input={"command": "ls src/"})])
        # researcher：只读，直接给结论
        return LLMResponse(text="调研完成：当前是空项目，无历史代码。")


async def main() -> None:
    workspace = Path(__file__).resolve().parent.parent
    orch = await Orchestrator.create(
        MockLLM(), workspace,
        {"name": "设备态势页面重写", "description": "演示并行调度 + 真实工具"},
    )
    print(f"\n=== Session 创建: {orch.session_id} ===")
    print("用户：帮我重写设备态势页面的左右面板\n")

    await orch.handle_user_message("帮我重写设备态势页面的左右面板")

    print("\n=== 编排结束 ===")
    print(f"工作目录: {workspace}")
    print(f"落盘位置: {orch.session_dir}")
    print(f"生成的文件: {sorted(p.name for p in (workspace / 'src').glob('*'))}")


if __name__ == "__main__":
    asyncio.run(main())
