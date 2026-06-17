"""编排器：Leader 循环 + 并行调度 + 上下文隔离 + 可恢复（asyncio 版）

核心机制（见 protocol/coordination-spec.md §4）：
    1. Leader 调 LLM → 解析 dispatch_task（一轮可 0~N 个）
    2. 多个 dispatch → 创建多个 Task（落盘）
    3. 无依赖任务 → asyncio.gather 并发执行（★ 并行本质 ★）
    4. 每个专家 = 独立 LLM 上下文 + 独立 ToolExecutor（隔离）
    5. 专家完成 → 结果落盘 + 发消息到 leader 收件箱
    6. Leader 下一轮读收件箱 → 继续，直到 finish

相比 TS 版的改进：名字池跟踪活跃专家，并行任务不会撞同名。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .llm import LLMClient, LLMRequest, ToolDef
from .prompts import load_prompt
from .storage import Storage, new_id, now_iso
from .tools import ToolExecutor, executor_for_role
from .types import (
    ROLE_TOOLS,
    TOOL_SCHEMAS,
    DispatchInput,
    Member,
    Role,
    Session,
    Task,
)

# ─── Leader 专用工具定义 ────────────────────────────────────

LEADER_TOOLS: list[ToolDef] = [
    ToolDef(
        name="dispatch_task",
        description=(
            "派遣一个专家执行任务。要在同一轮并行派多个专家，"
            "就在本次响应里多次调用本工具。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "role": {
                    "type": "string",
                    "enum": ["researcher", "planner", "coder", "reviewer", "tester"],
                },
                "subject": {"type": "string", "description": "任务标题（≤40字）"},
                "prompt": {"type": "string", "description": "给专家的完整自包含指令"},
                "expertName": {"type": "string", "description": "可选：指定专家人名"},
                "dependsOn": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "依赖的 taskId 列表",
                },
            },
            "required": ["role", "subject", "prompt"],
        },
    ),
    ToolDef(
        name="finish",
        description="所有任务完成且通过验证后调用，结束本次编排。",
        input_schema={
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    ),
]


# 输出回调类型：默认 print，可替换为 UI/日志
OutputFn = Callable[[str], None]


class Orchestrator:
    def __init__(
        self,
        llm: LLMClient,
        workspace: str | Path,
        session_id: str,
        *,
        command_timeout: int = 120,
        output: OutputFn | None = None,
    ) -> None:
        self.llm = llm
        self.workspace = Path(workspace).resolve()
        self.session_id = session_id
        self.storage = Storage(session_id, workdir=self.workspace / "sessions")
        self.command_timeout = command_timeout
        self._output = output or self._default_output
        self.session: Session  # create/resume 后赋值

        # 名字池 + 活跃专家跟踪（改进点：并行不撞名）
        self._name_pool = ["Alex", "Lee", "Taylor", "Jimmy", "Jay", "Robin", "Felix", "Chris", "Ben"]
        self._name_cursor = 0

    @staticmethod
    def _default_output(text: str) -> None:
        print(text)

    # ─── 生命周期 ───────────────────────────────────────────

    @classmethod
    async def create(
        cls,
        llm: LLMClient,
        workspace: str | Path,
        opts: dict[str, Any],
        **kwargs: Any,
    ) -> Orchestrator:
        session_id = new_id()
        orch = cls(llm, workspace, session_id, **kwargs)
        await orch.storage.ensure()
        orch.session = Session(
            session_id=session_id,
            name=opts["name"],
            description=opts.get("description", ""),
            status="active",
            members=[Member(team_id="leader", name="Leader", role="leader", model=opts.get("model", ""))],
            created_at=now_iso(),
            updated_at=now_iso(),
        )
        await orch.storage.save_session(orch.session)
        return orch

    @classmethod
    async def resume(
        cls,
        llm: LLMClient,
        workspace: str | Path,
        session_id: str,
        **kwargs: Any,
    ) -> Orchestrator:
        """从磁盘恢复（可恢复性，见规范 §6）"""
        orch = cls(llm, workspace, session_id, **kwargs)
        session = await orch.storage.load_session()
        if session is None:
            raise FileNotFoundError(f"session {session_id} 不存在")
        orch.session = session

        # ★ 恢复关键：中断的 in_progress 降级为 pending
        tasks = await orch.storage.load_tasks()
        reset = 0
        for t in tasks.values():
            if t.status == "in_progress":
                t.status = "pending"
                await orch.storage.save_task(t)
                reset += 1
        if reset:
            orch._output(f"[resume] 已将 {session_id} 的 {reset} 个中断任务重置为 pending")
        return orch

    # ─── 对外：处理用户消息 ─────────────────────────────────

    async def handle_user_message(self, text: str) -> None:
        await self.storage.push_message(
            "leader",
            {"from": "user", "to": "leader", "type": "notification",
             "summary": "用户消息", "text": text},
        )
        await self._run_loop()

    @property
    def session_dir(self) -> Path:
        return self.storage.session_dir

    # ─── 编排循环 ───────────────────────────────────────────

    async def _run_loop(self) -> None:
        max_turns = 30  # 防死循环
        for _ in range(max_turns):
            await self._run_ready_tasks()           # 先把就绪任务跑完
            finished = await self._run_leader_turn()  # Leader 处理收件箱、派新活
            if finished:
                break
            # 无新任务、无就绪、无未读 → 退出
            tasks = await self.storage.load_tasks()
            has_pending = any(t.status == "pending" for t in tasks.values())
            inbox = await self.storage.load_inbox("leader")
            has_unread = any(not m.read for m in inbox.messages)
            if not has_pending and not has_unread:
                break

    async def _run_leader_turn(self) -> bool:
        tasks = await self.storage.load_tasks()
        inbox = await self.storage.load_inbox("leader")
        unread = [m for m in inbox.messages if not m.read]

        system = load_prompt("leader")
        context = self._build_leader_context(unread, list(tasks.values()))

        resp = await self.llm.call(LLMRequest(
            system=system,
            model=self._leader_model(),
            messages=[{"role": "user", "content": context}],
            tools=LEADER_TOOLS,
        ))

        if unread:
            await self.storage.mark_read("leader", [m.message_id for m in unread])

        if resp.finish:
            self.session.status = "completed"
            await self.storage.save_session(self.session)
            return True

        # ★ 一轮多个 dispatch_task → 全部建任务 ★
        for call in resp.tool_calls:
            if call.tool == "dispatch_task":
                await self._create_task_from_dispatch(call.input)

        if resp.text.strip():
            self._output(f"\n[Leader] {resp.text.strip()}\n")
        return False

    async def _run_ready_tasks(self) -> None:
        """就绪队列：跑所有依赖满足的 pending 任务，循环直到无新就绪"""
        while True:
            tasks = await self.storage.load_tasks()
            ready = [t for t in tasks.values() if self._is_ready(t, tasks)]
            if not ready:
                break
            # ★ asyncio.gather 并发执行所有就绪任务 ★
            await asyncio.gather(*[self._run_expert(t) for t in ready])

    @staticmethod
    def _is_ready(task: Task, all_tasks: dict[str, Task]) -> bool:
        if task.status != "pending":
            return False
        deps = [all_tasks.get(d) for d in task.dependencies]
        return all(d is not None and d.status == "completed" for d in deps)

    # ─── 单个专家执行（独立上下文 + 独立工具执行器）──────────

    async def _run_expert(self, task: Task) -> None:
        task.status = "in_progress"
        if task.owner is None:
            task.owner = await self._assign_expert(task.agent_role)
        await self.storage.save_task(task)

        expert_id = task.owner
        try:
            system = load_prompt(task.agent_role)
            if task.agent_role == "leader":
                raise RuntimeError("Leader 不应作为专家执行（角色错配）")

            # 每个专家独立工具执行器（权限按角色）
            executor = executor_for_role(
                task.agent_role, self.workspace, command_timeout=self.command_timeout,
            )
            tools = self._build_expert_tools(task.agent_role)

            output = await self._run_expert_to_completion(task, system, tools, executor)

            task.status = "completed"
            task.result = output[:500]
            await self.storage.save_task(task)
            await self.storage.save_expert_output(expert_id, output)
            await self.storage.push_message("leader", {
                "from": expert_id, "to": "leader", "type": "result",
                "summary": f"{task.subject} 完成", "text": output, "task_id": task.id,
            })
        except Exception as e:  # noqa: BLE001
            task.status = "failed"
            task.result = f"ERROR: {e}"
            await self.storage.save_task(task)
            await self.storage.push_message("leader", {
                "from": expert_id, "to": "leader", "type": "notification",
                "summary": f"{task.subject} 失败", "text": str(e), "task_id": task.id,
            })

    async def _run_expert_to_completion(
        self, task: Task, system: str, tools: list[ToolDef], executor: ToolExecutor,
    ) -> str:
        """专家多轮循环：调工具直到不再产出工具调用"""
        messages: list[dict[str, Any]] = [{"role": "user", "content": task.description}]

        for _ in range(20):  # 最多 20 步
            resp = await self.llm.call(LLMRequest(
                system=system, messages=messages, tools=tools,
            ))
            if not resp.tool_calls:
                return resp.text  # 无工具调用 = 最终回复

            messages.append({"role": "assistant", "content": resp.text or "..."})
            for call in resp.tool_calls:
                if call.tool == "ask_leader":
                    # 专家反问 → 任务 blocked，等 Leader 下轮答复
                    task.status = "blocked"
                    await self.storage.save_task(task)
                    await self.storage.push_message("leader", {
                        "from": task.owner, "to": "leader", "type": "question",
                        "summary": f"{task.subject} 需要澄清",
                        "text": str(call.input.get("question", "")), "task_id": task.id,
                    })
                    return f"[blocked] 专家提问：{call.input.get('question')}"
                result = await executor.execute(call.tool, call.input)
                messages.append({
                    "role": "user",
                    "content": f"[tool {call.tool} result]\n{result}",
                })
        return "[达到最大步数，强制结束]"

    # ─── 任务创建 ───────────────────────────────────────────

    async def _create_task_from_dispatch(self, raw: dict[str, Any]) -> Task:
        inp = DispatchInput(
            role=raw["role"],
            subject=raw["subject"],
            prompt=raw["prompt"],
            expert_name=raw.get("expertName"),
            depends_on=raw.get("dependsOn", []),
        )
        existing = await self.storage.load_tasks()
        task_id = str(len(existing) + 1)
        expert_id = (inp.expert_name or await self._assign_expert(inp.role)).lower()

        # 首次派遣 → 注册成员
        if not any(m.team_id == expert_id for m in self.session.members):
            self.session.members.append(Member(
                team_id=expert_id,
                name=inp.expert_name or expert_id,
                role=inp.role,
            ))
            await self.storage.save_session(self.session)

        task = Task(
            id=task_id, session_id=self.session_id,
            subject=inp.subject, description=inp.prompt,
            status="pending", owner=expert_id, agent_role=inp.role,
            dependencies=inp.depends_on, active_form=inp.subject,
            created_at=now_iso(), updated_at=now_iso(),
        )
        await self.storage.save_task(task)
        return task

    # ─── 改进的名字池：避开活跃专家 ─────────────────────────

    async def _assign_expert(self, role: Role) -> str:
        """从名字池挑一个当前不在执行任务的专家人名。

        改进点：扫描 in_progress 的 owner，避开它们，确保并行的两个 coder
        不会都叫 Lee。
        """
        tasks = await self.storage.load_tasks()
        active = {t.owner for t in tasks.values() if t.status == "in_progress" and t.owner}

        for _ in range(len(self._name_pool)):
            name = self._name_pool[self._name_cursor % len(self._name_pool)]
            self._name_cursor += 1
            if name.lower() not in active:
                return name.lower()
        # 极端情况（所有名字都在忙）→ 仍给一个，不强卡
        name = self._name_pool[self._name_cursor % len(self._name_pool)]
        self._name_cursor += 1
        return name.lower()

    # ─── 辅助 ───────────────────────────────────────────────

    def _leader_model(self) -> str:
        leader = next((m for m in self.session.members if m.role == "leader"), None)
        return leader.model if leader else ""

    def _build_expert_tools(self, role: Role) -> list[ToolDef]:
        """从 ROLE_TOOLS + TOOL_SCHEMAS 构造专家可用工具的 ToolDef"""
        tools: list[ToolDef] = []
        for name in ROLE_TOOLS.get(role, []):
            tools.append(ToolDef(
                name=name,
                description=f"工具: {name}",
                input_schema=TOOL_SCHEMAS.get(name, {"type": "object", "properties": {}}),
            ))
        return tools

    def _build_leader_context(self, unread: list, tasks: list[Task]) -> str:
        inbox_block = (
            "\n---\n".join(f"[来自 {m.frm}] {m.summary}\n{m.text}" for m in unread)
            if unread else "（收件箱为空）"
        )
        task_block = (
            "\n".join(
                f"- [{t.status}] #{t.id} ({t.agent_role}/{t.owner or '?'}) {t.subject}"
                for t in tasks
            )
            if tasks else "（暂无任务）"
        )
        return (
            "## 收件箱（未读）\n" + inbox_block +
            "\n\n## 任务状态快照\n" + task_block +
            "\n\n请根据以上信息决定下一步：派新专家、等结果、还是收尾。"
            "记得先向用户说明你的意图。"
        )
