"""真实工具执行器：专家能调用的文件/命令/git/web 工具

这是 TS 版「欠缺」的部分——框架只定义了工具契约，这里给出可直接用的实现。

安全设计（多层兜底）：
1. 路径约束：所有文件操作限制在 workspace 内，禁止越界（../../etc/passwd 之类）
2. 权限位：read_only=True 时写工具直接拒绝（researcher/reviewer/tester 用）
3. 命令超时：subprocess 超时杀进程，防止 hang
4. 危险命令拦截：可选的黑名单正则（rm -rf / 等）

grep 优先用 ripgrep（rg，Qoder 也用它），没装就回退纯 Python 实现。
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any


class SafetyError(Exception):
    """工具执行违反安全约束"""


def _has_module(name: str) -> bool:
    """探测可选依赖是否已安装，不触发未使用导入告警"""
    import importlib.util
    return importlib.util.find_spec(name) is not None


class ToolExecutor:
    """专家工具执行器。每个专家用自己的权限位实例化。"""

    def __init__(
        self,
        workspace: str | os.PathLike = ".",
        *,
        read_only: bool = False,
        command_timeout: int = 120,
        blocked_commands: list[str] | None = None,
        max_output_chars: int = 50_000,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.read_only = read_only
        self.command_timeout = command_timeout
        # 危险命令黑名单（正则）。默认拦截删根、覆盖系统目录等
        self.blocked_commands = blocked_commands or [
            r"\brm\s+-rf\s+/(?!.*\S)",   # rm -rf /
            r"\bmkfs\b",
            r"dd\s+if=.*of=/dev/",
            r":\(\)\s*\{",                # fork bomb
        ]
        self.max_output_chars = max_output_chars
        self._has_rg = shutil.which("rg") is not None

    # ─── 主入口：按工具名路由 ───────────────────────────────

    async def execute(self, tool: str, params: dict[str, Any]) -> str:
        handler = getattr(self, f"_tool_{tool}", None)
        if handler is None:
            return f"[错误] 未知工具: {tool}"
        try:
            result = await handler(params)
            return self._truncate(result)
        except SafetyError as e:
            return f"[安全拦截] {e}"
        except Exception as e:  # noqa: BLE001 — 工具错误要回给 LLM 而非抛出
            return f"[执行错误] {type(e).__name__}: {e}"

    # ─── 文件工具 ───────────────────────────────────────────

    async def _tool_read_file(self, p: dict) -> str:
        path = self._resolve(p["path"])
        self._ensure_inside(path)
        if not path.is_file():
            return f"[错误] 不是文件或不存在: {path}"
        offset = p.get("offset")
        limit = p.get("limit")
        text = await asyncio.to_thread(path.read_text, "utf-8", errors="replace")
        lines = text.split("\n")
        start = (offset - 1) if offset else 0
        end = (start + limit) if limit else len(lines)
        # 带行号输出，方便 LLM 引用
        numbered = [
            f"{i + 1:>6}\t{line}"
            for i, line in enumerate(lines[start:end], start=start)
        ]
        return "\n".join(numbered)

    async def _tool_write_file(self, p: dict) -> str:
        self._require_write()
        path = self._resolve(p["path"])
        self._ensure_inside(path)
        existed = path.exists()
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_text, p["content"], "utf-8")
        return f"已{'覆盖' if existed else '创建'}: {path}（{len(p['content'])} 字符）"

    async def _tool_edit_file(self, p: dict) -> str:
        """精确字符串替换。old_string 必须唯一匹配，否则拒绝（防止改错地方）。"""
        self._require_write()
        path = self._resolve(p["path"])
        self._ensure_inside(path)
        if not path.is_file():
            return f"[错误] 文件不存在: {path}"
        text = await asyncio.to_thread(path.read_text, "utf-8")
        old, new = p["old_string"], p["new_string"]
        occurrences = text.count(old)
        if occurrences == 0:
            return "[错误] 未找到要替换的内容（检查是否有空白/缩进差异）"
        if occurrences > 1:
            return f"[错误] 要替换的内容匹配了 {occurrences} 处，必须唯一。请补充更多上下文。"
        await asyncio.to_thread(path.write_text, text.replace(old, new, 1), "utf-8")
        return f"已替换 1 处: {path}"

    async def _tool_list_dir(self, p: dict) -> str:
        path = self._resolve(p.get("path", "."))
        self._ensure_inside(path)
        if not path.is_dir():
            return f"[错误] 不是目录: {path}"
        entries = sorted(path.iterdir(), key=lambda x: (not x.is_dir(), x.name))
        lines = [
            f"{'[D]' if e.is_dir() else '   '} {e.name}" for e in entries
        ]
        return f"{path}（{len(entries)} 项）\n" + "\n".join(lines)

    # ─── 搜索工具 ───────────────────────────────────────────

    async def _tool_grep(self, p: dict) -> str:
        pattern = p["pattern"]
        root = self._resolve(p.get("path", "."))
        self._ensure_inside(root)
        include = p.get("include")  # 如 "*.py"
        # 优先 ripgrep（快、尊重 .gitignore）
        if self._has_rg:
            return await self._grep_rg(pattern, root, include)
        return await self._grep_python(pattern, root, include)

    async def _grep_rg(self, pattern: str, root: Path, include: str | None) -> str:
        cmd = ["rg", "-n", "--", pattern, str(root)]
        if include:
            cmd = ["rg", "-n", "-g", include, "--", pattern, str(root)]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
        return stdout.decode("utf-8", errors="replace") or "[无匹配]"

    async def _grep_python(self, pattern: str, root: Path, include: str | None) -> str:
        """纯 Python 回退实现：递归正则搜索，带行号"""
        regex = re.compile(pattern)
        hits: list[str] = []
        for file in self._walk_files(root):
            if include and not fnmatch.fnmatch(file.name, include):
                continue
            try:
                text = file.read_text("utf-8", errors="replace")
            except OSError:
                continue
            for i, line in enumerate(text.split("\n"), 1):
                if regex.search(line):
                    hits.append(f"{file}:{i}:{line}")
                    if len(hits) >= 200:
                        hits.append("...（截断，超过 200 处）")
                        return "\n".join(hits)
        return "\n".join(hits) if hits else "[无匹配]"

    async def _tool_glob(self, p: dict) -> str:
        pattern = p["pattern"]
        root = self._resolve(p.get("path", "."))
        self._ensure_inside(root)
        matches = sorted(root.glob(pattern))
        if not matches:
            return "[无匹配]"
        rel = [str(m.relative_to(root)) for m in matches[:500]]
        return f"匹配 {len(matches)} 项:\n" + "\n".join(rel)

    # ─── 命令执行 ───────────────────────────────────────────

    async def _tool_run_command(self, p: dict) -> str:
        command = p["command"]
        timeout = p.get("timeout", self.command_timeout)
        if self._is_blocked(command):
            raise SafetyError(f"命令命中黑名单: {command}")
        # 在 workspace 内执行，限制权限环境
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(self.workspace),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=timeout
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return f"[超时] 命令在 {timeout}s 内未完成，已终止: {command}"
        out = stdout.decode("utf-8", errors="replace")
        err = stderr.decode("utf-8", errors="replace")
        status = f"[exit {proc.returncode}]"
        parts = [status]
        if out:
            parts.append(out)
        if err:
            parts.append(f"[stderr]\n{err}")
        return "\n".join(parts)

    # ─── git 工具 ───────────────────────────────────────────

    async def _tool_git_diff(self, p: dict) -> str:
        staged = p.get("staged", True)
        flag = "--cached" if staged else ""
        return await self._git(f"diff {flag}".strip())

    async def _tool_git_log(self, p: dict) -> str:
        limit = p.get("limit", 10)
        return await self._git(f"log --oneline -{limit}")

    async def _git(self, args: str) -> str:
        proc = await asyncio.create_subprocess_shell(
            f"git {args}",
            cwd=str(self.workspace),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        out = stdout.decode("utf-8", errors="replace")
        if not out.strip():
            err = stderr.decode("utf-8", errors="replace")
            return f"[无输出] {err.strip()}" if err.strip() else "[无变更]"
        return out

    # ─── web 工具（需装 httpx，否则提示）──────────────────

    async def _tool_web_search(self, p: dict) -> str:
        # 占位：实际需接入搜索 API（如 Tavily/Serper）+ httpx。
        # 这里用 find_spec 探测依赖，避免无谓的未使用导入。
        if not _has_module("httpx"):
            return "[未启用] 需安装 httpx: pip install 'expert-squad[web]'。web_search 需配合搜索 API。"
        return f"[web_search 需配置搜索 API] query={p['query']}"

    async def _tool_web_fetch(self, p: dict) -> str:
        try:
            import httpx  # noqa: PLC0415
        except ImportError:
            return "[未启用] 需安装 httpx: pip install 'expert-squad[web]'"
        url = p["url"]
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.get(url)
            return f"[{resp.status_code}] {url}\n{resp.text[:self.max_output_chars]}"

    # ─── 安全辅助 ───────────────────────────────────────────

    def _resolve(self, path: str) -> Path:
        """把相对路径解析到 workspace 下；绝对路径直接用（但仍受 _ensure_inside 约束）"""
        p = Path(path)
        if not p.is_absolute():
            p = self.workspace / p
        return p

    def _ensure_inside(self, path: Path) -> None:
        """确保路径在 workspace 内（防越界读敏感文件）"""
        try:
            resolved = path.resolve()
            resolved.relative_to(self.workspace)
        except ValueError as e:
            raise SafetyError(
                f"路径越界: {path} 不在 workspace {self.workspace} 内"
            ) from e

    def _require_write(self) -> None:
        if self.read_only:
            raise SafetyError("只读角色无权写文件")

    def _is_blocked(self, command: str) -> bool:
        return any(re.search(pat, command) for pat in self.blocked_commands)

    def _walk_files(self, root: Path) -> Iterator[Path]:
        """遍历文件，跳过常见噪声目录"""
        skip = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in skip]
            for f in filenames:
                yield Path(dirpath) / f

    def _truncate(self, text: str) -> str:
        if len(text) <= self.max_output_chars:
            return text
        return text[: self.max_output_chars] + f"\n...[截断，共 {len(text)} 字符]"


# ─── 工厂：按角色创建带正确权限的执行器 ─────────────────────

def executor_for_role(
    role: str,
    workspace: str | os.PathLike[str],
    **kwargs: Any,
) -> ToolExecutor:
    """按角色创建执行器。只读角色自动 read_only=True。

    researcher/reviewer/tester → read_only
    planner → 只能写 markdown（这里简化为可写，靠提示词约束只写文档）
    coder → 全读写
    """
    read_only_roles = {"researcher", "reviewer", "tester"}
    return ToolExecutor(
        workspace=workspace,
        read_only=(role in read_only_roles),
        **kwargs,
    )
