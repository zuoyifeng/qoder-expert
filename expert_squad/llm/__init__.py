"""LLM 客户端抽象层（provider 无关）

核心契约：call(req) 返回 LLMResponse，其中 tool_calls 可有多个——
这就是「一次多委派 = 并行」的来源。任何 provider 只要能把响应里的
多个工具调用收集进 tool_calls 列表，就能驱动并行调度。

具体实现：
    expert_squad.llm.anthropic_client.AnthropicClient   — Claude / qwen 经 Anthropic 协议
    expert_squad.llm.openai_client.OpenAIClient         — OpenAI 兼容（通义/DeepSeek/Qwen/本地）

按需安装对应 SDK：
    pip install 'expert-squad[anthropic]'   或   pip install 'expert-squad[openai]'
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..types import LLMResponse, ToolCall


@dataclass
class ToolDef:
    """工具定义（喂给 LLM 的中立格式，各 client 翻译成自家 schema）"""
    name: str
    description: str
    input_schema: dict[str, Any]  # JSON Schema


@dataclass
class LLMRequest:
    """LLM 单次调用入参"""
    system: str
    messages: list[dict[str, Any]]  # [{"role": "user"|"assistant", "content": str}]
    tools: list[ToolDef] = field(default_factory=list)
    model: str = ""  # 空=用 client 默认
    max_tokens: int = 4096


@runtime_checkable
class LLMClient(Protocol):
    """实现这个接口接入任意 LLM provider。

    关键：解析响应时，必须把**所有**工具调用收集进 tool_calls 列表——
    一条响应里多个 tool_use 就是并行的来源。
    """

    async def call(self, req: LLMRequest) -> LLMResponse: ...


__all__ = ["ToolDef", "LLMRequest", "LLMClient", "LLMResponse", "ToolCall"]
