#!/usr/bin/env python3
"""定位记忆仓库根目录与 skill 目录。

记忆仓库根目录的解析顺序:
1. 环境变量 `AGENT_MEMORY_DIR`(显式指定,优先级最高)
2. 从本脚本所在目录向上找第一个包含 `manifest.json` 的目录
   (支持 `<repo>/skills/memory-sync/scripts/` 这种 skill/submodule 布局)
3. 旧布局回退:`<repo>/scripts/<script>.py` → 上一级目录

独立安装到 `~/.claude/skills/memory-sync/` 时,祖先目录里通常没有
`manifest.json`,此时必须通过 `AGENT_MEMORY_DIR` 指定记忆仓库根目录。
"""
import os


def skill_dir():
    """本 skill 的根目录(scripts/ 的上一级)。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_repo_dir():
    """返回记忆仓库根目录的绝对路径。"""
    env = os.environ.get("AGENT_MEMORY_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    here = os.path.dirname(os.path.abspath(__file__))
    cur = here
    while True:
        if os.path.isfile(os.path.join(cur, "manifest.json")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return os.path.dirname(here)
