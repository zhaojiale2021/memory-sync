#!/usr/bin/env python3
"""双向同步一组文件(本地目录 ↔ 仓库目录),用「上次同步状态」做三方判定。

背景 —— 原先 sync.sh 的拷贝是**方向固定**的:
  push 无条件用本地覆盖仓库;pull 无条件用仓库覆盖本地。
于是两个问题:
  1. 在仓库侧改过的文件,会被本地旧副本静默覆盖(只留一个 .conflict-* 备份,
     新版反而降级成备份文件);
  2. **删除永远不会传播** —— 仓库里删掉的文件,下次 push 会被本地副本复活。

本脚本维护一个机器本地状态文件(仓库相对路径 → 上次同步后的内容 sha256),
据此判定每个文件该往哪边走:

    L = 本地哈希   R = 仓库哈希   S = 上次同步哈希

    L == R                    → 无操作
    L != R, R == S            → 本地侧改过     → 本地 → 仓库
    L != R, L == S            → 仓库侧改过     → 仓库 → 本地
    L != R, 两侧都 != S        → 真冲突         → 保留仓库版,本地版存为 .conflict-*
    仅一侧存在, 缺失侧 == S    → 该侧被删除     → 删除传播
    仅一侧存在, S 为 None      → 新增           → 复制到另一侧
    两侧都存在且不同, S 为 None → 无法判定(新机器/外部改动) → 比 mtime,新者胜

状态文件默认 <仓库>/.git/agent-memory-sync-state.json(文件名沿用历史命名):
机器本地、不进版本库、git reset --hard 也不会动它。
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass


def log(*a):
    print("[sync-files]", *a, file=sys.stderr)


def sha256(path):
    """文件内容哈希;不存在返回 None。"""
    if not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def walk(root, exclude_marker):
    """列出 root 下的文件,返回 {相对路径: 绝对路径}。

    exclude_marker 用**中缀**匹配:冲突备份名形如 `a.md.conflict-<host>-<时间戳>`,
    标记在中间,用 endswith 判断会漏掉。
    """
    out = {}
    if not os.path.isdir(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        # .git 可能是目录(普通仓库)或文件(submodule 的 gitdir 指针),两者都不是同步内容;
        # __pycache__/*.pyc 是运行时产物,也不该复制到 ~/.claude/skills 或进状态文件
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
        for fn in filenames:
            if fn == ".git":
                continue
            if exclude_marker and exclude_marker in fn:
                continue
            ap = os.path.join(dirpath, fn)
            out[os.path.relpath(ap, root).replace(os.sep, "/")] = ap
    return out


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(path, state):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, ensure_ascii=False, indent=0, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def load_known_paths(path):
    """读「历史上出现过的仓库路径」集合(由 sync.sh 从 git 历史生成)。

    用途:区分「本地新增的文件」与「仓库侧删掉、但本地还留着的文件」。
    两者在没有状态记录时长得一模一样(都是「仅本地有 + S 为 None」),
    但后者会把已经删掉的文件推回仓库。凡是**在 git 历史里出现过**的路径,
    一律按「仓库侧删除」处理。
    """
    if not path:
        return frozenset()
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return frozenset(l.strip() for l in f if l.strip())
    except OSError:
        return frozenset()


def reconcile(src, dst, key_prefix, state, host, ts, exclude_marker=".conflict-",
              dry_run=False, label="", known_paths=frozenset(), repo_key=""):
    """把 src(本地) 与 dst(仓库) 对齐。返回 (counts, ok)"""
    src_files = walk(src, exclude_marker)
    dst_files = walk(dst, exclude_marker)
    counts = {"push": 0, "pull": 0, "conflict": 0,
              "delete_local": 0, "delete_repo": 0, "skip": 0}
    prefix = key_prefix.rstrip("/")
    repo_prefix = (repo_key or key_prefix).rstrip("/")

    def key(rel):
        return "%s/%s" % (prefix, rel)

    def was_in_repo(rel):
        return ("%s/%s" % (repo_prefix, rel)) in known_paths

    def backup(path):
        bak = "%s.conflict-%s-%s" % (path, host, ts)
        if not dry_run:
            shutil.copy2(path, bak)
        return os.path.basename(bak)

    def copy(a, b):
        if not dry_run:
            os.makedirs(os.path.dirname(b) or ".", exist_ok=True)
            shutil.copy2(a, b)

    for rel in sorted(set(src_files) | set(dst_files)):
        # 始终用 root + rel 拼出两侧路径：文件只存在于一侧时，
        # walk() 的字典里那一侧是 None，直接拿来 copy/remove 会炸
        sp = src_files.get(rel) or os.path.join(src, rel)
        dp = dst_files.get(rel) or os.path.join(dst, rel)
        L = sha256(sp) if rel in src_files else None
        R = sha256(dp) if rel in dst_files else None
        S = state.get(key(rel))

        if L is not None and R is not None and L == R:
            state[key(rel)] = L
            continue

        action = None
        if L is not None and R is not None:
            if S is not None and R == S:
                action = "push"
            elif S is not None and L == S:
                action = "pull"
            elif S is None:
                # 无法三方判定(新机器首次同步 / 外部改动):比 mtime
                action = "push" if mtime(sp) >= mtime(dp) else "pull"
            elif L == R:
                action = None
            else:
                action = "conflict"
        elif L is not None:                      # 仅本地有
            # 两种情况长得一样(都是「仅本地有 + S 为 None」),必须分开:
            #   以前同步过(S 非 None)         → 仓库侧删了它,本地这份是残留 → 删本地
            #   在 git 历史里出现过            → 同上(状态文件还没建立时的兜底)
            #   从未入库                       → 本地新增 → 推上去
            action = "delete_local" if (S is not None or was_in_repo(rel)) else "push"
        else:                                    # 仅仓库有
            # 对称:以前同步过而现在本地没有,是**本地侧删了**它 → 删除仓库副本
            action = "pull" if S is None else "delete_repo"

        if action == "push":
            # 仓库侧 == S(未改过),覆盖不丢东西,无需备份
            copy(sp, dp)
            counts["push"] += 1
            state[key(rel)] = L
        elif action == "pull":
            # 本地侧 == S(未改过),覆盖不丢东西,无需备份
            # (旧实现无条件备份,会在每次多机同步后留下一堆无用的 .conflict-* 噪音)
            copy(dp, sp)
            counts["pull"] += 1
            state[key(rel)] = R
        elif action == "conflict":
            bak = backup(sp)
            copy(dp, sp)
            counts["conflict"] += 1
            log("%s%s 两侧都改过,保留仓库版,本地版备份为 %s" % (label, rel, bak))
            state[key(rel)] = R
        elif action == "delete_local":
            if not dry_run:
                os.remove(sp)
            counts["delete_local"] += 1
            log("%s%s 仓库侧已删除 → 删除本地副本" % (label, rel))
            state.pop(key(rel), None)
        elif action == "delete_repo":
            if not dry_run:
                os.remove(dp)
            counts["delete_repo"] += 1
            log("%s%s 本地侧已删除 → 删除仓库副本" % (label, rel))
            state.pop(key(rel), None)
        else:
            counts["skip"] += 1

    return counts


def main():
    ap = argparse.ArgumentParser(description="双向同步一组文件(三方判定)")
    ap.add_argument("--state", required=True, help="状态文件(机器本地)")
    ap.add_argument("--src", required=True, help="本地目录")
    ap.add_argument("--dst", required=True, help="仓库目录")
    ap.add_argument("--key", required=True, help="状态键前缀,如 memory/<name>/<slug>")
    ap.add_argument("--repo-key", default="",
                    help="仓库相对路径前缀(如 memory/<name>),用于查 git 历史;缺省用 --key")
    ap.add_argument("--known-paths", default="",
                    help="「历史上出现过的仓库路径」清单文件(sync.sh 从 git 历史生成)")
    ap.add_argument("--label", default="", help="日志前缀")
    ap.add_argument("--exclude-marker", default=".conflict-", help="跳过的文件名标记(中缀)")
    ap.add_argument("--reset-state", action="store_true",
                    help="先丢掉该前缀下的全部状态(本地目录是刚建的/重装的,一切按新增处理,"
                         "避免把「整目录不存在」误判成「另一侧删光了」而批量删除)")
    ap.add_argument("--host", default="unknown")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    state = load_state(args.state)
    if args.reset_state:
        pfx = args.key.rstrip("/") + "/"
        n = len(state)
        state = {k: v for k, v in state.items() if not k.startswith(pfx)}
        log("%s重装/新建本地目录,--reset-state 丢掉 %d 条状态" % (args.label, n - len(state)))
    counts = reconcile(args.src, args.dst, args.key, state,
                       args.host, ts, args.exclude_marker, args.dry_run, args.label,
                       load_known_paths(args.known_paths), args.repo_key)
    if not args.dry_run:
        save_state(args.state, state)

    changed = sum(v for k, v in counts.items() if k != "skip")
    if changed:
        log("%s本地→仓库 %d ｜ 仓库→本地 %d ｜ 冲突 %d ｜ 删除本地 %d ｜ 删除仓库 %d"
            % (args.label, counts["push"], counts["pull"], counts["conflict"],
               counts["delete_local"], counts["delete_repo"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
