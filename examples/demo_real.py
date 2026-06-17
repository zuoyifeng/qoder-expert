"""真实 LLM 演示：接入 Anthropic 或 OpenAI 兼容 provider

运行（Anthropic）:
    export ANTHROPIC_API_KEY=sk-...
    pip install 'expert-squad[anthropic]'
    python examples/demo_real.py anthropic "帮我给这个 Python 项目加一个 hello 函数"

运行（通义/Qwen，OpenAI 兼容）:
    export DASHSCOPE_API_KEY=sk-...
    pip install 'expert-squad[openai]'
    python examples/demo_real.py qwen "帮我给这个项目加 README"

运行（DeepSeek）:
    export DEEPSEEK_API_KEY=sk-...
    python examples/demo_real.py deepseek "..."

第一个参数选 provider：anthropic / qwen / deepseek / openai
第二个参数是用户需求。
"""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from expert_squad.llm import LLMClient  # noqa: E402
from expert_squad.orchestrator import Orchestrator  # noqa: E402


def build_client(provider: str) -> LLMClient:
    """按 provider 构造客户端。覆盖主流场景。"""
    if provider == "anthropic":
        from expert_squad.llm.anthropic_client import AnthropicClient
        return AnthropicClient(
            api_key=os.environ.get("ANTHROPIC_API_KEY"),
            model="claude-sonnet-4-6",
        )
    if provider == "qwen":
        # 通义千问 DashScope 的 OpenAI 兼容口
        from expert_squad.llm.openai_client import OpenAIClient
        return OpenAIClient(
            model="qwen-plus",
            api_key=os.environ.get("DASHSCOPE_API_KEY"),
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
    if provider == "deepseek":
        from expert_squad.llm.openai_client import OpenAIClient
        return OpenAIClient(
            model="deepseek-chat",
            api_key=os.environ.get("DEEPSEEK_API_KEY"),
            base_url="https://api.deepseek.com",
        )
    if provider == "openai":
        from expert_squad.llm.openai_client import OpenAIClient
        return OpenAIClient(model="gpt-4.1")
    raise SystemExit(f"未知 provider: {provider}（可选: anthropic/qwen/deepseek/openai）")


async def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    provider = sys.argv[1]
    user_request = sys.argv[2]

    workspace = Path.cwd()
    client = build_client(provider)

    orch = await Orchestrator.create(
        client, workspace,
        {"name": "真实任务", "description": user_request[:80]},
    )
    print(f"\n=== Session: {orch.session_id} | provider: {provider} ===")
    print(f"需求: {user_request}\n")

    await orch.handle_user_message(user_request)
    print(f"\n=== 结束 | 落盘: {orch.session_dir} ===")


if __name__ == "__main__":
    asyncio.run(main())
