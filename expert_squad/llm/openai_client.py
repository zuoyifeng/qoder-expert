"""OpenAI 兼容客户端实现

覆盖：OpenAI 官方、通义千问(DashScope compatible)、DeepSeek、Moonshot、
本地模型(vLLM/Ollama 的 OpenAI 兼容口)等——只要支持 function calling 即可。

安装: pip install 'expert-squad[openai]'

常见 base_url：
    通义/Qwen:  https://dashscope.aliyuncs.com/compatible-mode/v1   (key: DASHSCOPE_API_KEY)
    DeepSeek:   https://api.deepseek.com
    Moonshot:   https://api.moonshot.cn/v1

解析要点：message.tool_calls 是列表，每个 function.arguments 是 JSON 字符串，
全部解析收集进 tool_calls（并行来源）。
"""

from __future__ import annotations

import json
import os
from typing import Any

from ..types import LLMResponse, ToolCall
from . import LLMClient, LLMRequest, ToolDef


class OpenAIClient(LLMClient):
    def __init__(
        self,
        model: str = "gpt-4.1",
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> None:
        try:
            from openai import AsyncOpenAI  # noqa: PLC0415
        except ImportError as e:
            raise ImportError(
                "未安装 openai SDK。请运行: pip install 'expert-squad[openai]'"
            ) from e
        self._client = AsyncOpenAI(
            api_key=api_key or os.environ.get("OPENAI_API_KEY"),
            base_url=base_url,
        )
        self.model = model

    async def call(self, req: LLMRequest) -> LLMResponse:
        tools = [_to_openai_tool(t) for t in req.tools] if req.tools else None
        kwargs: dict[str, Any] = {
            "model": req.model or self.model,
            "messages": [{"role": "system", "content": req.system}, *req.messages],
            "max_tokens": req.max_tokens,
        }
        if tools:
            kwargs["tools"] = tools

        resp = await self._client.chat.completions.create(**kwargs)
        return _parse_response(resp)


def _to_openai_tool(t: ToolDef) -> dict[str, Any]:
    """中立 ToolDef → OpenAI tools schema（function calling 格式）"""
    return {
        "type": "function",
        "function": {
            "name": t.name,
            "description": t.description,
            "parameters": t.input_schema,
        },
    }


def _parse_response(resp: Any) -> LLMResponse:
    """把 OpenAI 响应解析成中立 LLMResponse。"""
    msg = resp.choices[0].message
    text = msg.content or ""
    tool_calls: list[ToolCall] = []
    finish = False

    raw_calls = getattr(msg, "tool_calls", None) or []
    for call in raw_calls:
        name = call.function.name
        # arguments 是 JSON 字符串，解析成 dict
        try:
            args = json.loads(call.function.arguments) if call.function.arguments else {}
        except json.JSONDecodeError:
            args = {"_raw": call.function.arguments}

        if name == "finish":
            finish = True
            if isinstance(args, dict) and args.get("summary"):
                text = f"{args['summary']}\n{text}".strip()
        else:
            tool_calls.append(ToolCall(tool=name, input=args))

    return LLMResponse(text=text, tool_calls=tool_calls, finish=finish)
