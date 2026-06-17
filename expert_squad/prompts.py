"""提示词加载器：从 prompts/*.md 读取角色系统提示词

让提示词保持为可移植 markdown（非硬编码字符串），便于非程序员维护、版本管理、
跨语言复用（TS 版用的是同一套 .md）。
"""

from __future__ import annotations

import re
from pathlib import Path

from .types import Role

# prompts/ 在包的上一级目录（项目根）
_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

# 角色 → 所在文件。Leader 单独一文件；其余都在 experts.md
_ROLE_FILE: dict[str, str] = {
    "leader": "leader.md",
    "researcher": "experts.md",
    "planner": "experts.md",
    "coder": "experts.md",
    "reviewer": "experts.md",
    "tester": "experts.md",
}


def load_prompt(role: Role) -> str:
    """加载某角色系统提示词（剥离 markdown 元信息，返回纯正文）"""
    filename = _ROLE_FILE.get(role)
    if not filename:
        raise ValueError(f"未知角色: {role}")
    raw = (_PROMPTS_DIR / filename).read_text(encoding="utf-8")

    if filename == "leader.md":
        return _strip_header(raw)
    return _extract_section(raw, role)


def _strip_header(md: str) -> str:
    """去掉顶部的 > 引用块和 # 标题，从第一个 ## 开始"""
    lines = md.split("\n")
    start = 0
    for i, line in enumerate(lines):
        if line.startswith("## "):
            start = i
            break
    return "\n".join(lines[start:]).strip()


def _extract_section(md: str, role: str) -> str:
    """从 experts.md 提取指定角色段落。

    匹配形如「## 角色 3：Coder（编码工程师）— ...」——角色标识紧跟在
    「角色 N：」之后、中英文括号之前。
    """
    pattern = re.compile(rf"## 角色 \d+：{role}[（(]", re.IGNORECASE)
    match = pattern.search(md)
    if not match:
        raise ValueError(f"experts.md 中未找到角色 {role} 的段落")

    rest = md[match.start():]
    # 截取到下一个「## 角色 N」或文件末尾
    next_match = re.search(r"^## 角色 \d+", rest[1:], re.MULTILINE)
    section = rest if not next_match else rest[: next_match.start() + 1]
    return section.strip()
