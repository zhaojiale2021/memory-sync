#!/usr/bin/env python3
"""SessionStart hook:向会话注入本工作区记忆的轻提示(Claude Code additionalContext)。

- 从 stdin 读 hook JSON,用 cwd 匹配 manifest 的 localPaths(最长前缀)
- 命中且仓库 memory/<name>/MEMORY.md 存在时输出 additionalContext,否则静默退出
- 目的:兜底「写完忘了写记忆」——每次开会话提醒一次,零打断、零 LLM 调用

用法: 由 hooks/hooks.json 的 SessionStart 调用(可从 stdin 收到 hook 事件 JSON)
环境变量: AGENT_MEMORY_DIR(仓库路径)、MANIFEST_PATH(manifest 路径)
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import manifest_io  # noqa: E402  (共享册 + 本机册的合并视图)
import repo_paths  # noqa: E402  (定位记忆仓库根目录)

# 强制 UTF-8 输入输出:Windows 中文环境下 Python 默认按 GBK 读写,
# 而 hook 的 stdin(含中文 cwd 路径)与 stdout(additionalContext JSON)
# 都是 UTF-8,不强制会匹配失败 / 输出乱码
try:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

MAX_CONFLICT_LIST = 5

# 索引行尾的晋升标记；语法与 scripts/vault_candidates.py 保持一致
VAULT_CANDIDATE_MARK = "vault:candidate"


def native_path_str(path):
    """规整为本机可读路径:MSYS 风格(/d/work)转盘符、盘符大写、统一正斜杠。"""
    p = path.replace("\\", "/")
    if os.name == "nt":
        m = re.match(r"^/([A-Za-z])/", p)
        if m:
            p = m.group(1).upper() + ":" + p[2:]
        if len(p) > 1 and p[1] == ":":
            p = p[0].upper() + p[1:]
    return p


def norm(path):
    """匹配用的规范形式:统一正斜杠(保留 UNC 的 // 前缀)、去尾斜杠、Windows 下转小写。

    不能直接用 os.path.normcase:Windows 下它会把分隔符转成反斜杠,
    使 `cwd.startswith(localPath + "/")` 的子目录前缀比较永远失败。
    """
    p = native_path_str(path)
    prefix = "//" if p.startswith("//") else ""
    p = prefix + re.sub(r"/+", "/", p[len(prefix):]).rstrip("/")
    return p.lower() if os.name == "nt" else p


def find_workspace(cwd, manifest):
    """返回 (name, localPath);localPath 是 cwd 的最长匹配前缀。"""
    entries = manifest_io.load(manifest)["workspaces"]
    c = norm(cwd)
    best = None
    for w in entries:
        if "slugs" in w:
            paths = w.get("localPaths") or []
        elif "slug" in w:
            paths = [w.get("localPath", "")]
        else:
            continue
        for p in paths:
            if not p:
                continue
            np = norm(p)
            if c == np or c.startswith(np + "/"):
                if best is None or len(np) > len(norm(best[1])):
                    best = (w["name"], p)
    return best


def count_vault_candidates(index_path):
    """MEMORY.md 里标了 `vault:candidate` 的索引行数（读不到就返回 0，不阻断注入）。"""
    try:
        with open(index_path, encoding="utf-8", errors="replace") as f:
            return sum(1 for line in f if VAULT_CANDIDATE_MARK in line)
    except OSError:
        return 0


def main():
    repo = repo_paths.find_repo_dir()
    manifest = os.environ.get("MANIFEST_PATH") or os.path.join(repo, "manifest.json")
    repo = native_path_str(repo)
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}
    cwd = payload.get("cwd") or os.getcwd()

    if not os.path.isfile(manifest):
        return 0
    match = find_workspace(cwd, manifest)
    if not match:
        return 0
    name = match[0]
    mem_dir = os.path.join(repo, "memory", name)
    index = os.path.join(mem_dir, "MEMORY.md")
    if not os.path.isfile(index):
        return 0

    repo_disp = repo
    try:
        files = [f for f in os.listdir(mem_dir) if f.endswith(".md")]
    except OSError:
        files = []
    n = len(files)
    conflicts = sorted(f for f in files if ".conflict-" in f)

    text = (
        "[memory-sync] 本工作区「%s」已有 %d 条跨会话记忆,索引: %s/memory/%s/MEMORY.md\n"
        "- 动手前先查索引(常见根因/踩坑/约定),避免重复排查已解决的问题;\n"
        "- 会话中得出可复用结论(根因、坑位、流程、约定)时写回记忆并在 MEMORY.md 加一行索引"
        "(Claude Code 直接用 memory 工具写本工作区记忆即可,同步由 hook 自动完成);\n"
        "- 与已有记忆冲突时更新原条目,不要新增重复条目。"
        % (name, n, repo_disp, name)
    )
    if conflicts:
        shown = ", ".join(conflicts[:MAX_CONFLICT_LIST])
        more = "" if len(conflicts) <= MAX_CONFLICT_LIST else " 等 %d 个" % len(conflicts)
        text += "\n⚠ 该工作区有 %d 个未处理的冲突备份待人工合并: %s%s" % (len(conflicts), shown, more)

    n_cand = count_vault_candidates(index)
    if n_cand:
        text += ("\n- 本工作区有 %d 条记忆标了 `vault:candidate`,可由晋升任务沉淀到个人知识库"
                 "(判据与标记写法见 memory-sync skill 的「知识库晋升」节)。" % n_cand)

    print(json.dumps(
        {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
