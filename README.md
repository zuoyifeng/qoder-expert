# Expert Squad (Python)

> Leader + 多专家并行 多智能体框架的 Python 实现，对标 Qoder Experts Mode。
> 与同目录的 TS 版（`../expert-squad/`）共用同一套 `prompts/` 和 `protocol/`，
> 本目录是 asyncio + 真实工具 + 多 provider 的「补全版」。

**核心**：一个 Leader 调度 + `asyncio.gather` 并行多专家 + 角色即提示词 + 上下文隔离 + 状态全落盘可恢复。

```
用户需求
   │  handle_user_message()
   ▼
┌─────────┐  dispatch_task ×N（一轮多个 = 并行）
│ Leader  │ ─────────────────┬────────────────┐
└─────────┘                  ▼                ▼
   ▲  ▲              ┌──────────────┐  ┌──────────────┐
   │  │   汇报        │  Coder Lee   │  │ Coder Taylor │  ← asyncio.gather
   │  └──────────────┤  独立上下文   │  │  独立上下文   │     各自 ToolExecutor
   │                 │  独立工具集   │  │  独立工具集   │
   │                 └──────────────┘  └──────────────┘
   └────────────────────────── 结果落盘 + 收件箱
```

---

## 相比 TS 版补全了什么

| 缺口 | TS 版 | Python 版 |
|------|-------|----------|
| **工具执行器** | 只给契约，未实现 | ✅ `tools.py`：read/write/edit/grep/glob/run_command/git，带沙箱路径约束+只读强制 |
| **LLM 客户端** | 只给接口 | ✅ `llm/`：Anthropic + OpenAI 兼容（覆盖通义/DeepSeek/Qwen/本地） |
| **名字池** | 简单轮转 | ✅ 跟踪活跃专家，并行任务不撞名 |
| **并发模型** | Promise.all | asyncio.gather（真异步，LLM 调用并发不阻塞） |
| **类型检查** | tsc | ruff + mypy strict |

---

## 安装

```bash
# 核心：零运行时依赖（纯 stdlib）
pip install -e .

# 按需装 LLM provider（可选 extra）
pip install -e '.[anthropic]'     # Claude / qwen 经 Anthropic 协议
pip install -e '.[openai]'        # OpenAI / 通义 / DeepSeek / 本地
pip install -e '.[all]'           # 全装
```

---

## 快速开始

### 1. Mock 演示（无需 API key，验证调度+工具+持久化）

```bash
python examples/demo_mock.py
```

这会跑通完整链路：Leader 派 researcher → 并行派 2 个 coder（**真的用 write_file 写出文件**）→ tester（**真的用 run_command 验证**）→ finish。除了 LLM 是假的，调度/并行/工具/落盘全是真的。

### 2. 接真实 LLM

```bash
# Anthropic Claude
export ANTHROPIC_API_KEY=sk-ant-...
python examples/demo_real.py anthropic "帮我在项目里加一个 utils.py 工具函数"

# 通义千问（OpenAI 兼容）
export DASHSCOPE_API_KEY=sk-...
python examples/demo_real.py qwen "给这个项目加个 hello 函数"

# DeepSeek
export DEEPSEEK_API_KEY=sk-...
python examples/demo_real.py deepseek "..."
```

### 3. 自己的代码里用

```python
import asyncio
from expert_squad import Orchestrator
from expert_squad.llm.anthropic_client import AnthropicClient

async def main():
    client = AnthropicClient(model="claude-sonnet-4-6")
    orch = await Orchestrator.create(
        client, workspace="/path/to/your/project",
        opts={"name": "我的任务", "description": "..."},
    )
    await orch.handle_user_message("帮我重构 auth 模块")

asyncio.run(main())
```

**恢复中断的 session**：
```python
orch = await Orchestrator.resume(client, workspace, session_id="abc123")
await orch.handle_user_message("继续")
```

---

## 文件地图

```
expert-squad-python/
├── README.md
├── pyproject.toml                    核心零依赖 + provider 可选 extra
├── prompts/                          ★ 与 TS 版共用（语言无关 markdown）
│   ├── leader.md
│   ├── experts.md
│   └── template.md
├── protocol/coordination-spec.md     ★ 与 TS 版共用（协调规范）
│
├── expert_squad/
│   ├── __init__.py
│   ├── types.py                      dataclass：Session/Task/Inbox/Role + 工具映射/Schema
│   ├── storage.py                    async JSON 持久化 + 收件箱
│   ├── prompts.py                    markdown 提示词加载器
│   ├── tools.py            ★ NEW     真实工具执行器（文件/命令/git/web + 安全约束）
│   ├── orchestrator.py               ★ asyncio 编排引擎 + 改进名字池
│   └── llm/
│       ├── __init__.py               LLMClient Protocol + ToolDef + LLMRequest
│       ├── anthropic_client.py ★ NEW  Anthropic 实现
│       └── openai_client.py   ★ NEW  OpenAI 兼容实现（通义/DeepSeek/Qwen）
│
└── examples/
    ├── demo_mock.py                  无 key 演示（验证调度+工具+持久化）
    └── demo_real.py                  真实 LLM（anthropic/qwen/deepseek/openai）
```

---

## 核心机制速览

### 并行 = asyncio.gather（规范 §4.2）

```python
# orchestrator.py:_run_ready_tasks
ready = [t for t in tasks.values() if is_ready(t, tasks)]
await asyncio.gather(*[self._run_expert(t) for t in ready])  # ★ 并发执行
```

Leader 在一轮响应里返回 N 个 `dispatch_task` → 创建 N 个无依赖任务 → `asyncio.gather` 并发。
**并行的能力上限取决于 LLM 能否在一轮里产出多个 tool_use。**

### 角色即提示词 + 工具裁剪（规范 §3）

```python
# tools.py:executor_for_role
read_only_roles = {"researcher", "reviewer", "tester"}  # 只读
ToolExecutor(workspace, read_only=(role in read_only_roles))
```

researcher 的 ToolExecutor `read_only=True`，即使提示词被绕过，write_file 也会被 `_require_write()` 拦截。**双重兜底。**

### 状态全落盘 = 可恢复（规范 §6）

```
sessions/<sessionId>/{session.json, tasks/*.json, inboxes/*.json, experts/*.output}
```

`Orchestrator.resume()` 重建状态，把中断的 `in_progress` 降级为 `pending` 重跑。

### 多 provider 统一

`LLMClient` 是 Protocol，三家 client 都把响应里的**多个工具调用**收集进 `LLMResponse.tool_calls`——
这是 provider 无关的并行来源。

---

## 与 TS 版的对应

| 概念 | TS 版 | Python 版 |
|------|-------|----------|
| 并发 | `Promise.all` | `asyncio.gather` |
| 异步入口 | async/await | `async def` + `asyncio.run()` |
| 类型 | interface/type | dataclass + Literal + Protocol |
| 工具实现 | ❌ 契约 only | ✅ `tools.py` 全实现 |
| LLM 实现 | ❌ 接口 only | ✅ Anthropic + OpenAI 兼容 |
| 提示词/规范 | `prompts/` `protocol/` | **同一套文件**（语言无关） |

---

## 局限与诚实说明

1. **web_search 是占位**：`tools.py` 里 web_search 需自行接搜索 API（Tavily/Serper）。web_fetch 已可用（需 httpx）。
2. **grep 优先用 rg**：没装 ripgrep 回退纯 Python（慢但可用）。`pip` 装不了 rg，需 `brew install ripgrep`。
3. **并行受限于 LLM**：弱模型可能不在一轮里产出多个 tool_use → 并行降级为串行。这是模型能力，非框架问题。
4. **无 UI**：只 print 日志。要可视化读 `sessions/` 下的 JSON。
5. **planner 权限简化**：planner 给了 write_file（用于写 design.md），靠提示词约束只写文档，未在工具层限制只能写 .md。

---

## 开发

```bash
pip install -e '.[dev]'
ruff check expert_squad/        # lint
mypy expert_squad/              # 类型检查（strict）
python examples/demo_mock.py    # 端到端验证
```

## License

MIT
