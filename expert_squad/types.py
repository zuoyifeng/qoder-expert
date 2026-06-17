"""Expert Squad 数据结构定义

与 protocol/coordination-spec.md §2 一一对应。
全部用 stdlib dataclass，可安全 json 序列化——状态全在磁盘，进程可随时恢复。

对标 Qoder 的 ~/.qoder/cache/experts/<sessionId>/ 结构。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# ─────────────────────────────────────────────────────────────
# 枚举（用 Literal 保证类型安全，新增角色见 prompts/template.md）
# ─────────────────────────────────────────────────────────────

Role = Literal[
    "leader",
    "researcher",
    "planner",
    "coder",
    "reviewer",
    "tester",
]

SessionStatus = Literal["active", "paused", "completed", "failed"]
TaskStatus = Literal["pending", "in_progress", "completed", "failed", "blocked"]
MessageType = Literal["notification", "result", "question", "handoff"]

# 专家可用工具。Leader 不在此列（它只有 dispatch_task / finish）。
ToolName = Literal[
    "read_file", "write_file", "edit_file", "list_dir",
    "grep", "glob", "run_command",
    "git_diff", "git_log",
    "web_search", "web_fetch",
    "ask_leader",  # 专家反向询问 Leader
]


# ─────────────────────────────────────────────────────────────
# 角色 → 工具映射（最小权限原则）
# researcher 只读；coder 全读写；tester 只读+跑命令……
# 运行时按此裁剪传给 LLM 的工具列表，从工具层和提示词层双重兜底。
# ─────────────────────────────────────────────────────────────

ROLE_TOOLS: dict[Role, list[ToolName]] = {
    "leader": [],  # Leader 用 dispatch_task/finish，不走专家工具表
    "researcher": ["read_file", "list_dir", "grep", "glob", "web_search", "web_fetch", "ask_leader"],
    "planner": ["read_file", "list_dir", "grep", "glob", "write_file", "edit_file", "ask_leader"],
    "coder": ["read_file", "write_file", "edit_file", "list_dir", "grep", "glob", "run_command", "ask_leader"],
    "reviewer": ["read_file", "list_dir", "grep", "glob", "git_diff", "git_log", "ask_leader"],
    "tester": ["read_file", "list_dir", "grep", "glob", "run_command", "ask_leader"],
}

# 工具的 JSON Schema（喂给 LLM 的 input_schema）。专家工具都较简单，按需扩展。
TOOL_SCHEMAS: dict[ToolName, dict] = {
    "read_file": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "要读取的文件绝对或相对路径"},
            "offset": {"type": "integer", "description": "起始行（1-based），可选"},
            "limit": {"type": "integer", "description": "读取行数，可选"},
        },
        "required": ["path"],
    },
    "write_file": {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string", "description": "完整文件内容（覆盖写入）"},
        },
        "required": ["path", "content"],
    },
    "edit_file": {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old_string": {"type": "string", "description": "要替换的原文（必须唯一匹配）"},
            "new_string": {"type": "string"},
        },
        "required": ["path", "old_string", "new_string"],
    },
    "list_dir": {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "目录路径，默认工作目录"}},
    },
    "grep": {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "正则或关键字"},
            "path": {"type": "string", "description": "搜索目录，默认工作目录"},
            "include": {"type": "string", "description": "文件名 glob 过滤，如 *.py"},
        },
        "required": ["pattern"],
    },
    "glob": {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "glob 模式，如 **/*.ts"},
            "path": {"type": "string"},
        },
        "required": ["pattern"],
    },
    "run_command": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "shell 命令"},
            "timeout": {"type": "integer", "description": "超时秒数，默认 120"},
        },
        "required": ["command"],
    },
    "git_diff": {
        "type": "object",
        "properties": {
            "staged": {"type": "boolean", "description": "True=只看 staged，False=unstaged"},
        },
    },
    "git_log": {
        "type": "object",
        "properties": {"limit": {"type": "integer", "description": "条数，默认 10"}},
    },
    "web_search": {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
    "web_fetch": {
        "type": "object",
        "properties": {"url": {"type": "string"}},
        "required": ["url"],
    },
    "ask_leader": {
        "type": "object",
        "properties": {"question": {"type": "string", "description": "向 Leader 提的问题"}},
        "required": ["question"],
    },
}


# ─────────────────────────────────────────────────────────────
# 数据对象
# ─────────────────────────────────────────────────────────────

@dataclass
class Member:
    """团队成员。Leader 固定存在；专家在首次被派遣时动态加入。"""
    team_id: str       # 'leader' 或专家短 id（如 'alex'）
    name: str          # 显示名（人名）
    role: Role
    model: str = ""


@dataclass
class Session:
    """Session 元数据 → 落盘为 session.json"""
    session_id: str
    name: str
    description: str
    version: str = "v1"
    status: SessionStatus = "active"
    members: list[Member] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Task:
    """任务对象 → 落盘为 tasks/<id>.json。Leader 分配给专家的最小工作单元。"""
    id: str
    session_id: str
    subject: str
    description: str
    status: TaskStatus = "pending"
    owner: str | None = None
    agent_role: Role = "coder"
    dependencies: list[str] = field(default_factory=list)
    result: str = ""
    active_form: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass
class InboxMessage:
    """收件箱消息"""
    message_id: str
    frm: str           # 发送者 team_id（'user' 表示来自用户）。用 frm 避开 from 关键字
    to: str
    type: MessageType
    summary: str
    text: str
    task_id: str | None = None
    read: bool = False
    timestamp: str = ""


@dataclass
class Inbox:
    """收件箱 → 落盘为 inboxes/<team_id>.json。全双工异步通信。"""
    team_id: str
    messages: list[InboxMessage] = field(default_factory=list)


@dataclass
class DispatchInput:
    """dispatch_task 工具入参（Leader 调用）。对标规范 §4.1"""
    role: Role
    subject: str
    prompt: str
    expert_name: str | None = None
    depends_on: list[str] = field(default_factory=list)


@dataclass
class ToolCall:
    """LLM 返回的工具调用（标准化）。一轮可多个 → 并行来源"""
    tool: str          # ToolName | 'dispatch_task' | 'finish'
    input: dict


@dataclass
class LLMResponse:
    """LLM 单次调用结果"""
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish: bool = False  # 仅 Leader 用：是否调用 finish


# ─────────────────────────────────────────────────────────────
# 序列化辅助：dataclass <-> dict（落盘/读盘用）
# ─────────────────────────────────────────────────────────────

def _to_camel(s: str) -> str:
    """snake_case → camelCase，落盘格式与 Qoder/TS 版对齐"""
    parts = s.split("_")
    return parts[0] + "".join(p.title() for p in parts[1:])


def member_to_dict(m: Member) -> dict:
    return {
        "teamId": m.team_id, "name": m.name, "role": m.role, "model": m.model,
    }


def member_from_dict(d: dict) -> Member:
    return Member(
        team_id=d["teamId"], name=d["name"],
        role=d["role"], model=d.get("model", ""),
    )


def session_to_dict(s: Session) -> dict:
    return {
        "sessionId": s.session_id, "name": s.name, "description": s.description,
        "version": s.version, "status": s.status,
        "members": [member_to_dict(m) for m in s.members],
        "createdAt": s.created_at, "updatedAt": s.updated_at,
    }


def session_from_dict(d: dict) -> Session:
    return Session(
        session_id=d["sessionId"], name=d["name"], description=d["description"],
        version=d.get("version", "v1"), status=d.get("status", "active"),
        members=[member_from_dict(m) for m in d.get("members", [])],
        created_at=d.get("createdAt", ""), updated_at=d.get("updatedAt", ""),
    )


def task_to_dict(t: Task) -> dict:
    return {
        "id": t.id, "sessionId": t.session_id, "subject": t.subject,
        "description": t.description, "status": t.status, "owner": t.owner,
        "agentRole": t.agent_role, "dependencies": t.dependencies,
        "result": t.result, "activeForm": t.active_form,
        "createdAt": t.created_at, "updatedAt": t.updated_at,
    }


def task_from_dict(d: dict) -> Task:
    return Task(
        id=d["id"], session_id=d["sessionId"], subject=d["subject"],
        description=d["description"], status=d.get("status", "pending"),
        owner=d.get("owner"), agent_role=d.get("agentRole", "coder"),
        dependencies=d.get("dependencies", []), result=d.get("result", ""),
        active_form=d.get("activeForm", ""),
        created_at=d.get("createdAt", ""), updated_at=d.get("updatedAt", ""),
    )


def inbox_to_dict(ib: Inbox) -> dict:
    return {
        "teamId": ib.team_id,
        "messages": [
            {
                "messageId": m.message_id, "from": m.frm, "to": m.to,
                "type": m.type, "summary": m.summary, "text": m.text,
                "taskId": m.task_id, "read": m.read, "timestamp": m.timestamp,
            }
            for m in ib.messages
        ],
    }


def inbox_from_dict(d: dict) -> Inbox:
    return Inbox(
        team_id=d["teamId"],
        messages=[
            InboxMessage(
                message_id=m["messageId"], frm=m["from"], to=m["to"],
                type=m["type"], summary=m["summary"], text=m["text"],
                task_id=m.get("taskId"), read=m.get("read", False),
                timestamp=m.get("timestamp", ""),
            )
            for m in d.get("messages", [])
        ],
    )
