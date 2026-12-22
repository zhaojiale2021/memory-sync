#!/usr/bin/env python3
"""memory → vault 晋升候选采集:扫 MEMORY.md 索引行里的 `vault:candidate` 标记。

用法:
  vault_candidates.py --out candidates.json      # 采集候选(含正文,供 LLM 聚类成篇)
  vault_candidates.py                            # 打到 stdout
  vault_candidates.py --orphans                  # 只列「有文件但没进索引」的记忆
标记约定 —— 写在 memory/<工作区>/MEMORY.md 的**索引行尾**,不是 frontmatter:

  - [标题](file.md) — 摘要  `vault:candidate`            ← 待晋升
  - [标题](file.md) — 摘要  `vault:promoted` → [[笔记名]] ← 已入库,不再采集

为什么要读索引行而不是 frontmatter:memory 的 name/description 由工具写、
metadata.node_type/originSessionId/modified 由 harness 写,harness 重写文件时可能丢弃
未知键;MEMORY.md 是纯 Markdown、由 agent 维护,harness 不碰。且索引行天然自带
标题+摘要,无需 YAML 解析。

附带能力:orphans 列出「文件存在但 MEMORY.md 没有对应索引行」的记忆 ——
这些记忆不会被 SessionStart 注入,也不会被 render-agents.py 写进 AGENTS.md,
即对所有 agent 不可见。晋升前应先补索引。
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import repo_paths  # noqa: E402

REPO = repo_paths.find_repo_dir()
MEMORY_DIR = os.path.join(REPO, "memory")

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass


def log(*args):
    print("[vault-candidates]", *args, file=sys.stderr)


CANDIDATE_MARK = "vault:candidate"
PROMOTED_MARK = "vault:promoted"

# - [标题](file.md) — 摘要        （破折号可能是 — 或 -）
INDEX_LINE = re.compile(
    r"^\s*-\s*\[(?P<title>[^\]]*)\]\((?P<file>[^)]+)\)\s*(?:[-—]+)\s*(?P<summary>.*)$"
)
# 索引行尾的晋升标记（含 promoted 后的 → [[笔记名]]），喂给 LLM 前要剥掉
MARKER_TAIL = re.compile(r"\s*`vault:(?:candidate|promoted)`.*$")


def read_text(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def parse_frontmatter(text):
    """极简 frontmatter 解析:取顶层 name/description 与 metadata.type。

    容忍 `metadata: ` 的尾随空格与加引号的值;解析失败返回 {}。
    """
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    fm = {}
    in_metadata = False
    for raw in text[3:end].splitlines():
        if not raw.strip() or ":" not in raw:
            continue
        indent = len(raw) - len(raw.lstrip())
        key, _, val = raw.strip().partition(":")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if indent == 0:
            in_metadata = key == "metadata"
            if key in ("name", "description"):
                fm[key] = val
        elif in_metadata and key == "type":
            fm["type"] = val
    return fm


def strip_frontmatter(text):
    if not text.startswith("---"):
        return text.strip()
    end = text.find("\n---", 3)
    return text[end + 4:].strip() if end != -1 else text.strip()


def load_index(index_path):
    """filename -> {title, summary, marker}；marker ∈ {"", candidate, promoted}"""
    indexed = {}
    if not os.path.isfile(index_path):
        return indexed
    for line in read_text(index_path).splitlines():
        m = INDEX_LINE.match(line)
        if not m:
            continue
        fname = m.group("file").strip()
        if not fname.endswith(".md"):
            continue
        raw = m.group("summary").strip()
        if PROMOTED_MARK in raw:
            marker = "promoted"
        elif CANDIDATE_MARK in raw:
            marker = "candidate"
        else:
            marker = ""
        # 标记是给采集器看的，不要混进摘要喂给 LLM
        summary = MARKER_TAIL.sub("", raw).strip()
        indexed[fname] = {
            "title": m.group("title").strip(),
            "summary": summary,
            "marker": marker,
        }
    return indexed


def list_entries(ws_dir):
    """工作区里真正的记忆条目文件（排除索引与冲突备份）。"""
    out = []
    for fn in sorted(os.listdir(ws_dir)):
        if not fn.endswith(".md") or fn == "MEMORY.md" or ".conflict-" in fn:
            continue
        out.append(fn)
    return out


def scan(only_ws=None, max_body=0):
    candidates, orphans, workspaces = [], [], {}
    n_entries = n_promoted = 0

    for ws in sorted(os.listdir(MEMORY_DIR)):
        ws_dir = os.path.join(MEMORY_DIR, ws)
        if not os.path.isdir(ws_dir) or (only_ws and ws != only_ws):
            continue

        indexed = load_index(os.path.join(ws_dir, "MEMORY.md"))
        entries = list_entries(ws_dir)
        n_entries += len(entries)
        ws_cand = ws_orphan = 0

        for fn in entries:
            info = indexed.get(fn)
            path = os.path.join(ws_dir, fn)
            text = read_text(path)
            fm = parse_frontmatter(text)

            if info is None:
                orphans.append({
                    "workspace": ws,
                    "file": fn,
                    "type": fm.get("type", ""),
                    "description": fm.get("description", ""),
                })
                ws_orphan += 1
                continue

            if info["marker"] == "promoted":
                n_promoted += 1
                continue

            if info["marker"] == "candidate":
                body = strip_frontmatter(text)
                if max_body and len(body) > max_body:
                    body = body[:max_body] + "\n…(截断)"
                candidates.append({
                    "workspace": ws,
                    "file": fn,
                    "path": os.path.relpath(path, REPO).replace(os.sep, "/"),
                    "title": info["title"],
                    "summary": info["summary"],
                    "type": fm.get("type", ""),
                    "description": fm.get("description", ""),
                    "body": body,
                })
                ws_cand += 1

        workspaces[ws] = {
            "entries": len(entries),
            "candidates": ws_cand,
            "orphans": ws_orphan,
        }

    return {
        "generated": datetime.now().astimezone().isoformat(timespec="seconds"),
        "repo": REPO.replace(os.sep, "/"),
        "stats": {
            "workspaces": len(workspaces),
            "entries": n_entries,
            "candidates": len(candidates),
            "orphans": len(orphans),
            "promoted": n_promoted,
        },
        "workspaces": workspaces,
        "candidates": candidates,
        "orphans": orphans,
    }


def main():
    ap = argparse.ArgumentParser(description="采集 memory 里标记为 vault:candidate 的条目")
    ap.add_argument("--out", metavar="JSON", help="输出到文件（默认打到 stdout）")
    ap.add_argument("--workspace", help="只扫指定工作区")
    ap.add_argument("--orphans", action="store_true",
                    help="只输出未进索引的记忆文件（不采集候选）")
    ap.add_argument("--max-body-chars", type=int, default=0,
                    help="正文截断长度（0 = 不截断）")
    args = ap.parse_args()

    if not os.path.isdir(MEMORY_DIR):
        sys.exit("[vault-candidates] ERROR: 找不到记忆目录 %s" % MEMORY_DIR)

    data = scan(only_ws=args.workspace, max_body=args.max_body_chars)

    if args.orphans:
        data = {
            "generated": data["generated"],
            "stats": {"orphans": len(data["orphans"])},
            "orphans": data["orphans"],
        }

    text = json.dumps(data, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text + "\n")
        log("已写出 %s" % args.out)
    else:
        print(text)

    s = data["stats"]
    if args.orphans:
        log("未进索引的记忆: %d 条" % s["orphans"])
    else:
        log("工作区 %d 个 / 记忆 %d 条 / 候选 %d 条 / 未进索引 %d 条 / 已晋升 %d 条"
            % (s["workspaces"], s["entries"], s["candidates"], s["orphans"], s["promoted"]))


if __name__ == "__main__":
    main()
