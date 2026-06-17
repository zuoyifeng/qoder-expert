"""存储层：JSON 文件持久化 + 收件箱（async）

落盘结构（镜像 Qoder ~/.qoder/cache/experts/<sessionId>/）：
    <workdir>/sessions/<sessionId>/
      ├── session.json
      ├── tasks/<id>.json
      ├── inboxes/<team_id>.json
      └── experts/<team_id>.output

设计：每次操作都落盘，状态全在文件 → 进程可随时重启恢复。
文件 I/O 用 asyncio.to_thread 包裹，避免阻塞事件循环（LLM 调用才是真正的并发瓶颈）。
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

from .types import (
    Inbox,
    InboxMessage,
    Session,
    Task,
    inbox_from_dict,
    inbox_to_dict,
    session_from_dict,
    session_to_dict,
    task_from_dict,
    task_to_dict,
)


def now_iso() -> str:
    """ISO8601 时间戳（含时区）"""
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    """随机 id（用 secrets 比随机更稳；生产可换 uuid）"""
    return secrets.token_hex(6)


class Storage:
    """单个 session 的存储。所有方法都是 async。"""

    def __init__(self, session_id: str, workdir: str | os.PathLike = "sessions"):
        self.workdir = Path(workdir)
        self.session_id = session_id
        self.session_dir = self.workdir / session_id
        # 收件箱的读改写非原子；并行专家会同时 push 到 leader 收件箱，
        # 必须用锁串行化，否则并发写会损坏 JSON 文件。
        self._inbox_lock = asyncio.Lock()

    # ─── 初始化（幂等）──────────────────────────────────────

    async def ensure(self) -> None:
        for sub in ("tasks", "inboxes", "experts"):
            await asyncio.to_thread((self.session_dir / sub).mkdir, parents=True, exist_ok=True)

    # ─── Session 元数据 ─────────────────────────────────────

    async def load_session(self) -> Session | None:
        file = self.session_dir / "session.json"
        if not file.exists():
            return None
        raw = await asyncio.to_thread(file.read_text, "utf-8")
        return session_from_dict(json.loads(raw))

    async def save_session(self, session: Session) -> None:
        session.updated_at = now_iso()
        await self.ensure()
        await asyncio.to_thread(
            (self.session_dir / "session.json").write_text,
            json.dumps(session_to_dict(session), ensure_ascii=False, indent=2),
            "utf-8",
        )

    # ─── 任务 ───────────────────────────────────────────────

    async def load_tasks(self) -> dict[str, Task]:
        """加载全部任务，返回 id → Task 映射"""
        tasks_dir = self.session_dir / "tasks"
        result: dict[str, Task] = {}
        if not tasks_dir.exists():
            return result
        for f in tasks_dir.iterdir():
            if f.suffix != ".json":
                continue
            raw = await asyncio.to_thread(f.read_text, "utf-8")
            task = task_from_dict(json.loads(raw))
            result[task.id] = task
        return result

    async def save_task(self, task: Task) -> None:
        await asyncio.to_thread((self.session_dir / "tasks").mkdir, parents=True, exist_ok=True)
        task.updated_at = now_iso()
        await asyncio.to_thread(
            (self.session_dir / "tasks" / f"{task.id}.json").write_text,
            json.dumps(task_to_dict(task), ensure_ascii=False, indent=2),
            "utf-8",
        )

    # ─── 收件箱 ─────────────────────────────────────────────

    async def load_inbox(self, team_id: str) -> Inbox:
        file = self.session_dir / "inboxes" / f"{team_id}.json"
        if not file.exists():
            return Inbox(team_id=team_id, messages=[])
        raw = await asyncio.to_thread(file.read_text, "utf-8")
        return inbox_from_dict(json.loads(raw))

    async def push_message(
        self, to: str, msg: dict,
    ) -> Inbox:
        """向 to 的收件箱追加一条消息。msg 不含 messageId/read/timestamp（自动补）。"""
        # 加锁：load-modify-write 非原子，并行专家会同时写 leader 收件箱
        async with self._inbox_lock:
            await asyncio.to_thread((self.session_dir / "inboxes").mkdir, parents=True, exist_ok=True)
            inbox = await self.load_inbox(to)
            full = InboxMessage(
                message_id=new_id(),
                frm=msg["from"], to=to,
                type=msg.get("type", "notification"),
                summary=msg.get("summary", ""), text=msg.get("text", ""),
                task_id=msg.get("task_id"),
                read=False, timestamp=now_iso(),
            )
            inbox.messages.append(full)
            await asyncio.to_thread(
                (self.session_dir / "inboxes" / f"{to}.json").write_text,
                json.dumps(inbox_to_dict(inbox), ensure_ascii=False, indent=2),
                "utf-8",
            )
            return inbox

    async def mark_read(self, team_id: str, message_ids: list[str]) -> None:
        async with self._inbox_lock:
            inbox = await self.load_inbox(team_id)
            idset = set(message_ids)
            for m in inbox.messages:
                if m.message_id in idset:
                    m.read = True
            await asyncio.to_thread(
                (self.session_dir / "inboxes" / f"{team_id}.json").write_text,
                json.dumps(inbox_to_dict(inbox), ensure_ascii=False, indent=2),
                "utf-8",
            )

    # ─── 专家完整输出（可能很大，单独存）──────────────────

    async def save_expert_output(self, expert_id: str, output: str) -> None:
        await asyncio.to_thread((self.session_dir / "experts").mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(
            (self.session_dir / "experts" / f"{expert_id}.output").write_text, output, "utf-8",
        )

    async def load_expert_output(self, expert_id: str) -> str | None:
        file = self.session_dir / "experts" / f"{expert_id}.output"
        if not file.exists():
            return None
        return await asyncio.to_thread(file.read_text, "utf-8")
