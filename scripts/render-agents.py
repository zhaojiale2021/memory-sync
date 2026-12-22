#!/usr/bin/env python3
"""为每个工作区维护 <localPath>/AGENTS.md 里的「工程记忆」块(跨厂商记忆桥接)。

背景:记忆的权威副本在记忆仓库的 memory/<name>/,但 Codex/Copilot/Cursor 等
CLI 不会读 ~/.claude/projects/<slug>/memory/。AGENTS.md 是这些 CLI 通用的自动读取点,
本脚本把该工作区的记忆索引写进去,使记忆在任何 agent 厂商下都可用。

- 只维护 <!-- agent-memory:begin --> ... <!-- agent-memory:end --> 之间的内容,
  块外的用户内容原样保留;文件不存在则创建(标记名沿用历史命名,兼容已有块)
- 新建且未被 git 跟踪的 AGENTS.md 会登记进 .git/info/exclude,不让项目仓库变脏
- 内容无变化时不写文件(幂等);单个工作区失败只跳过,不影响其它工作区
- manifest 条目可加 "agentsMd": false 关闭该工作区的桥接

用法: render-agents.py [--dry-run] [--only <workspace-name>]
环境变量: AGENT_MEMORY_DIR(仓库路径)、MANIFEST_PATH(manifest 路径)
"""
import argparse
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import manifest_io  # noqa: E402  (共享册 + 本机册的合并视图)
import repo_paths  # noqa: E402  (定位记忆仓库根目录)

# 强制 UTF-8 输出:Windows 中文环境下 Python 默认按 GBK 写 stdout/stderr(日志乱码)
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

BEGIN = "<!-- agent-memory:begin -->"
END = "<!-- agent-memory:end -->"
MAX_INDEX_LINES = 200


def log(msg):
    print("[memory-sync] " + msg, file=sys.stderr)


def native_path_str(path):
    """规整为本机可读路径:MSYS 风格(/d/work)转盘符、盘符大写、统一正斜杠。

    避免同一台机器因调用方式不同(Git Bash 的 pwd vs Windows 路径)写出不同文本,
    导致每次同步都重写 AGENTS.md。
    """
    p = path.replace("\\", "/")
    if os.name == "nt":
        m = re.match(r"^/([A-Za-z])/", p)
        if m:
            p = m.group(1).upper() + ":" + p[2:]
        if len(p) > 1 and p[1] == ":":
            p = p[0].upper() + p[1:]
    return p


def load_workspaces(manifest):
    """解析 manifest(共享册 + 本机册),兼容 slugs 数组(新)与 slug 单值(旧)两种 schema。"""
    entries = manifest_io.load(manifest)["workspaces"]
    workspaces = []
    for w in entries:
        if "slugs" in w:
            paths = w.get("localPaths") or []
        elif "slug" in w:
            paths = [w.get("localPath", "")]
        else:
            log("manifest 工作区 %s 缺少 slug/slugs,跳过" % w.get("name"))
            continue
        workspaces.append({
            "name": w["name"],
            "paths": [p for p in paths if p],
            "enabled": w.get("agentsMd", True) is not False,
        })
    return workspaces


def render_block(name, repo, mem_dir, index_text, n_files, skill_doc):
    lines = [
        BEGIN,
        "## 工程记忆(memory-sync)",
        "",
        "本工作区的跨会话记忆由记忆仓库统一维护,任何 agent CLI 都可读写:",
        "",
        "- 记忆目录: `%s/memory/%s/`(共 %d 个 md,每条一个文件)" % (repo, name, n_files),
        "- 索引: `%s/memory/%s/MEMORY.md`(先读索引,再按需打开条目文件)" % (repo, name),
        "- 写入: 新的根因/踩坑/约定/流程结论 → 新增一个 md 文件,并在 MEMORY.md 加一行指针;"
        "同步脚本会自动 commit/push,并回填到各 agent 的记忆目录",
        "- 记忆规范: `%s`" % skill_doc,
    ]
    idx = index_text.strip().splitlines()
    if idx:
        lines += ["", "### 记忆索引(自动同步,以索引文件为准)", ""]
        lines += idx[:MAX_INDEX_LINES]
        if len(idx) > MAX_INDEX_LINES:
            lines += ["", "> …(共 %d 行,完整索引见上述 MEMORY.md)" % len(idx)]
    lines.append(END)
    return "\n".join(lines) + "\n"


def splice(existing, block):
    """把 block 嵌入 existing:替换标记块 / 追加到末尾。返回 None 表示标记损坏。"""
    if existing is None:
        return block
    b = existing.find(BEGIN)
    e = existing.find(END)
    if b == -1 and e == -1:
        if not existing:
            return block
        sep = "\n" if existing.endswith("\n\n") else ("\n\n" if existing.endswith("\n") else "\n\n")
        return existing + sep + block
    if b == -1 or e == -1 or e < b:
        return None
    tail = e + len(END)
    while tail < len(existing) and existing[tail] in "\r\n":
        tail += 1
    suffix = existing[tail:]
    return existing[:b] + block + (("\n" + suffix) if suffix else "")


def ensure_excluded(path, rel="AGENTS.md"):
    """新建的 AGENTS.md 若不是 git 已跟踪文件,写进 .git/info/exclude(仅本机生效)。"""
    if not os.path.exists(os.path.join(path, ".git")):
        return "not-a-repo"
    try:
        r = subprocess.run(["git", "-C", path, "ls-files", "--error-unmatch", "--", rel],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return "no-git"
    if r.returncode == 0:
        return "tracked"  # 已被跟踪:改动会出现在 git status,由使用者决定是否提交
    r = subprocess.run(["git", "-C", path, "rev-parse", "--git-common-dir"],
                       capture_output=True, text=True)
    common = (r.stdout or "").strip() if r.returncode == 0 else ".git"
    if not common:
        common = ".git"
    elif not os.path.isabs(common):
        common = os.path.join(path, common)
    excl = os.path.join(common, "info", "exclude")
    try:
        os.makedirs(os.path.dirname(excl), exist_ok=True)
        existing = ""
        if os.path.isfile(excl):
            with open(excl, encoding="utf-8", errors="replace") as f:
                existing = f.read()
        if any(line.strip() in ("AGENTS.md", "/AGENTS.md") for line in existing.splitlines()):
            return "already"
        with open(excl, "a", encoding="utf-8", newline="") as f:
            if existing and not existing.endswith("\n"):
                f.write("\n")
            f.write("# memory-sync 生成,勿提交\n/AGENTS.md\n")
        return "excluded"
    except OSError as exc:
        return "exclude-failed: %s" % exc


def write_block(target, block, dry_run):
    disp = native_path_str(target)
    existing = None
    if os.path.isfile(target):
        with open(target, encoding="utf-8", errors="replace", newline="") as f:
            existing = f.read()
    new = splice(existing, block)
    if new is None:
        log("跳过(标记块损坏,请手动检查 begin/end 标记): %s" % disp)
        return "broken"
    if new == existing:
        return "unchanged"
    if dry_run:
        log("[dry-run] 将写入: %s" % disp)
        return "dry-run"
    with open(target, "w", encoding="utf-8", newline="") as f:
        f.write(new)
    return "created" if existing is None else "updated"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default="", help="只处理指定工作区名")
    args = ap.parse_args()

    repo = repo_paths.find_repo_dir()
    manifest = os.environ.get("MANIFEST_PATH") or os.path.join(repo, "manifest.json")
    repo = native_path_str(repo)
    repo_disp = repo

    if not os.path.isfile(manifest):
        log("manifest 不存在: %s" % manifest)
        return 1

    skill_doc = os.path.join(repo, "skills", "memory-sync", "SKILL.md")
    if not os.path.isfile(skill_doc):
        skill_doc = os.path.join(repo_paths.skill_dir(), "SKILL.md")
    skill_doc = native_path_str(skill_doc)

    stats = {}
    for ws in load_workspaces(manifest):
        name = ws["name"]
        if args.only and args.only != name:
            continue
        if not ws["enabled"]:
            log("skip %s (manifest 标记 agentsMd: false)" % name)
            continue
        mem_dir = os.path.join(repo, "memory", name)
        index = os.path.join(mem_dir, "MEMORY.md")
        if not os.path.isfile(index):
            log("skip %s (仓库无 MEMORY.md)" % name)
            continue
        with open(index, encoding="utf-8", errors="replace") as f:
            index_text = f.read()
        try:
            n_files = len([f for f in os.listdir(mem_dir) if f.endswith(".md")])
        except OSError:
            n_files = 0
        block = render_block(name, repo_disp, mem_dir, index_text, n_files, skill_doc)
        for path in ws["paths"]:
            if not os.path.isdir(path):
                continue  # 本机无此工作区,静默跳过
            target = os.path.join(path, "AGENTS.md")
            try:
                result = write_block(target, block, args.dry_run)
            except OSError as exc:
                log("写入失败 %s: %s" % (target, exc))
                stats["failed"] = stats.get("failed", 0) + 1
                continue
            if result in ("created", "updated"):
                excl = ensure_excluded(path)
                log("%s: %s (git exclude: %s)" % (result, native_path_str(target), excl))
            stats[result] = stats.get(result, 0) + 1

    summary = ", ".join("%s=%d" % (k, v) for k, v in sorted(stats.items()))
    log("AGENTS.md 处理完成" + (": " + summary if summary else "(无本机工作区)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
