#!/usr/bin/env python3
"""把没登记的 claude 工程记忆目录自动补进 manifest.json。

**为什么需要**:claude 按 **cwd** 给每个工程建独立的 ~/.claude/projects/<slug>/memory,
而 manifest 只枚举了人工知道的 slug —— 在子目录工程(如 `D:\\work\\subproject`、
worktree、`feature/xxx`)里起的会话,其记忆就**从不参与同步,且没有任何报错**。

**做法**:扫 ~/.claude/projects,凡有记忆 md 而 slug 未登记的,补一条独立工作区。
- 补出来的条目写进 **`manifest.local.json`**(本机册,gitignore 掉),不是 `manifest.json`
  —— 自动条目按本机目录布局反推,只对本机有意义;写进共享册的话,两台机器各自往文件末尾
  追加条目,一 merge 就冲突,还会把各自机器上不存在的 localPath 带给对方。
- `name` 取工程路径末段(如 `demo-project`);重名则退回 slug —— 名字**必须唯一**,
  否则两个 slug 会抢同一个 `memory/<name>/MEMORY.md`。
- `localPath` 从该项目下最新会话的 `cwd` 字段取(session-context.py 靠它做最长前缀匹配,
  render-agents.py 靠它定位 AGENTS.md);取不到就留空,下游对空路径是安全的。
- 幂等:已登记(含本机册)、或列在 `skipSlugs` 的 slug 不动。
- 只增不删:本地目录消失时**不**摘条目(那会连带删仓库副本,风险大于收益)。

用法:
    python3 autoregister.py [--dry-run]     # sync.sh pull/push 会自动调用,失败不阻断同步
"""
import argparse
import glob
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import manifest_io  # noqa: E402
import repo_paths  # noqa: E402

# 中文 Windows 的控制台默认 GBK,日志里的中文会变乱码(与 sync_files.py 同款处理)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

REPO_DIR = repo_paths.find_repo_dir()
MANIFEST = os.environ.get("MANIFEST_PATH") or os.path.join(REPO_DIR, "manifest.json")


def default_projects():
    """两个路径都要认 sync.sh/测试用的覆盖变量(CLAUDE_PROJECTS_DIR):否则
    tests/test_sync.sh 跑起来会去扫**真实**的 ~/.claude/projects,把真工作区
    补进测试用的临时 manifest,测试就不再自洽。"""
    return (os.environ.get("CLAUDE_PROJECTS_DIR")
            or os.path.join(os.path.expanduser("~"), ".claude", "projects"))


PROJECTS = default_projects()
# 工作区名会变成仓库目录名 memory/<name>/:限制在安全字符集内
NAME_UNSAFE = re.compile(r"[^0-9A-Za-z._-]+")
# 读会话文件时最多扫这么多行(记忆目录的 cwd 在开头几条就出现)
SCAN_LINES = 300
SCAN_FILES = 5


def log(msg):
    """日志走 stderr(与 sync.sh 的约定一致,不污染调用方 stdout)。"""
    sys.stderr.write("[manifest] %s\n" % msg)


def norm_path(p):
    return (p or "").replace("\\", "/").rstrip("/")


def project_cwd(proj_dir):
    """该项目下出现最多(同频取最短)的 cwd —— 会话常 cd 到子目录,工程根更可靠。"""
    seen = Counter()
    files = sorted(glob.glob(os.path.join(proj_dir, "*.jsonl")),
                   key=os.path.getmtime, reverse=True)[:SCAN_FILES]
    for path in files:
        try:
            handle = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for i, line in enumerate(handle):
                if i >= SCAN_LINES:
                    break
                if '"cwd"' not in line:
                    continue
                try:
                    cwd = json.loads(line).get("cwd")
                except ValueError:
                    continue
                if cwd:
                    seen[norm_path(cwd)] += 1
    if not seen:
        return ""
    return sorted(seen.items(), key=lambda kv: (-kv[1], len(kv[0])))[0][0]


def derive_name(local_path, slug, used):
    """工作区名:路径末段 → 净化 → 撞名则退回 slug(slug 唯一,必然可用)。"""
    base = os.path.basename(norm_path(local_path)) if local_path else ""
    name = NAME_UNSAFE.sub("-", base).strip("-.")
    if not name or name.lower() in used:
        name = slug
    while name.lower() in used:
        name = "%s-2" % name
    return name


def memory_dirs(projects_dir):
    """~/.claude/projects 下「有记忆」的 slug → 项目目录(跳过只有 .conflict-* 备份的)。"""
    found = {}
    try:
        names = sorted(os.listdir(projects_dir))
    except OSError:
        return found
    for slug in names:
        proj = os.path.join(projects_dir, slug)
        mem = os.path.join(proj, "memory")
        if not os.path.isdir(mem):
            continue
        try:
            entries = os.listdir(mem)
        except OSError:
            continue
        if any(f.endswith(".md") and ".conflict-" not in f for f in entries):
            found[slug] = proj
    return found


def known_slugs(workspaces):
    """兼容两种 schema:slugs 数组(新)/ slug 单值(旧)。"""
    out = set()
    for w in workspaces:
        if w.get("slugs"):
            out.update(w["slugs"])
        elif w.get("slug"):
            out.add(w["slug"])
    return out


def build_entries(projects_dir, manifest):
    """返回需要补的工作区条目(不改动入参)。"""
    workspaces = manifest.get("workspaces") or []
    known = known_slugs(workspaces)
    skipped = set(manifest.get("skipSlugs") or [])
    used = {w.get("name", "").lower() for w in workspaces}
    added = []
    for slug, proj in sorted(memory_dirs(projects_dir).items()):
        if slug in known or slug in skipped:
            continue
        path = project_cwd(proj)
        name = derive_name(path, slug, used)
        used.add(name.lower())
        added.append({"name": name, "slugs": [slug], "localPaths": [path]})
        log("%s → 工作区 %s (localPath=%s)" % (slug, name, path or "<未知,留空>"))
    return added


def read_newline(path):
    """沿用文件现有的行尾:manifest.json 在本机是 CRLF,强行写 LF 会让整个文件变脏。"""
    try:
        with open(path, "rb") as handle:
            return "\r\n" if b"\r\n" in handle.read() else "\n"
    except OSError:
        return "\n"  # 本机册首次创建:它不进 git,行尾随意


def merged_view(manifest_path):
    """共享册 + 本机册的合并视图 —— 判断「已登记」要连本机册一起看,否则每轮都重复补。"""
    shared = manifest_io.read_one(manifest_path)
    local = manifest_io.read_one(manifest_io.local_path(manifest_path))
    return {"workspaces": shared["workspaces"] + local["workspaces"],
            "skipSlugs": shared["skipSlugs"] + local["skipSlugs"]}


def write_manifest(path, manifest, newline):
    text = json.dumps(manifest, ensure_ascii=False, indent=2).replace("\n", newline)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text + newline)


def main():
    parser = argparse.ArgumentParser(description="未登记工程目录 → manifest 自动补条目")
    parser.add_argument("--dry-run", action="store_true", help="只报要补什么,不写回")
    parser.add_argument("--projects", default=PROJECTS, help=argparse.SUPPRESS)
    parser.add_argument("--manifest", default=MANIFEST, help=argparse.SUPPRESS)
    parser.add_argument("--local", default="", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not os.path.isdir(args.projects):
        log("没有 %s,跳过" % args.projects)
        return 0
    if not os.path.isfile(args.manifest):
        log("共享册 %s 不存在,跳过(先跑 build-manifest.sh 或手工建)" % args.manifest)
        return 0

    added = build_entries(args.projects, merged_view(args.manifest))
    if not added:
        log("无新增工作区")
        return 0
    target = args.local or manifest_io.local_path(args.manifest)
    if args.dry_run:
        log("--dry-run:有 %d 个待补,未写回(会写 %s)" % (len(added), target))
        return 0
    local = manifest_io.read_one(target)
    local["workspaces"].extend(added)
    try:
        write_manifest(target, local, read_newline(target))
    except OSError as exc:
        log("写本机册失败:%s" % exc)
        return 1
    log("已写入 %s:%d 个工作区(下次 sync 生效;本机册不进 git)" % (target, len(added)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
