"""Anthropic Claude 客户端实现

安装: pip install 'expert-squad[anthropic]'
密钥: 环境变量 ANTHROPIC_API_KEY

解析要点：Anthropic 一条 assistant 消息的 content 是 block 列表，
其中 'tool_use' block 可有多个 → 全部收集进 tool_calls（并行来源）。
"""

from __future__ import annotations

import os
from typing import Any

from ..types import LLMResponse, ToolCall
from . import LLMClient, LLMRequest, ToolDef


class AnthropicClient(LLMClient):
    def __init__(
        self,
        api_key: str | None = None,
        model: str = "claude-sonnet-4-6",
        base_url: str | None = None,
    ) -> None:
        try:
            from anthropic import AsyncAnthropic  # noqa: PLC0415
        except ImportError as e:
            raise ImportError(
                "未安装 anthropic SDK。请运行: pip install 'expert-squad[anthropic]'"
            ) from e
        self._client = AsyncAnthropic(
            api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"),
            base_url=base_url,
        )
        self.model = model

    async def call(self, req: LLMRequest) -> LLMResponse:
        tools = [_to_anthropic_tool(t) for t in req.tools] if req.tools else None
        kwargs: dict[str, Any] = {
            "model": req.model or self.model,
            "system": req.system,
            "messages": req.messages,
            "max_tokens": req.max_tokens,
        }
        if tools:
            kwargs["tools"] = tools

        resp = await self._client.messages.create(**kwargs)
        return _parse_response(resp)


def _to_anthropic_tool(t: ToolDef) -> dict[str, Any]:
    """中立 ToolDef → Anthropic tools schema"""
    return {
        "name": t.name,
        "description": t.description,
        "input_schema": t.input_schema,
    }


def _parse_response(resp: Any) -> LLMResponse:
    """把 Anthropic 响应解析成中立 LLMResponse。

    content 是 block 列表：text block 拼成正文，tool_use block 全部收集。
    若有 name=='finish' 的 tool_use，标记 finish=True。
    """
    text_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    finish = False

    for block in resp.content:
        btype = getattr(block, "type", None)
        if btype == "text":
            text_parts.append(block.text)
        elif btype == "tool_use":
            if block.name == "finish":
                finish = True
                # finish 的 summary 作为正文追加
                if isinstance(block.input, dict) and block.input.get("summary"):
                    text_parts.append(str(block.input["summary"]))
            else:
                tool_calls.append(ToolCall(tool=block.name, input=dict(block.input)))

    return LLMResponse(text="\n".join(text_parts), tool_calls=tool_calls, finish=finish)
