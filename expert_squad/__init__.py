"""Expert Squad — Leader + 多专家并行 多智能体框架

快速开始：
    from expert_squad import Orchestrator
    from expert_squad.llm import LLMClient

核心机制（见 protocol/coordination-spec.md）：
    1. Leader 调用 LLM → 解析 dispatch_task 调用（一轮可多个）
    2. 多个 dispatch → asyncio.gather 并发执行（★ 并行本质 ★）
    3. 每个专家独立 LLM 上下文（隔离）
    4. 状态全落盘 → 可恢复
"""

from .orchestrator import Orchestrator
from .storage import Storage
from .types import (
    ROLE_TOOLS,
    TOOL_SCHEMAS,
    DispatchInput,
    Inbox,
    InboxMessage,
    LLMResponse,
    Member,
    Role,
    Session,
    Task,
    ToolCall,
)

__all__ = [
    "Orchestrator",
    "Storage",
    "Role", "Session", "Task", "Inbox", "Member", "InboxMessage",
    "DispatchInput", "ToolCall", "LLMResponse",
    "ROLE_TOOLS", "TOOL_SCHEMAS",
]
__version__ = "0.1.0"
