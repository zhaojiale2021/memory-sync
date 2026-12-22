#!/usr/bin/env python3
"""sync_files.py 三方判定单元测试。

    python3 tests/test_sync_files.py          # 直接跑(不需要 pytest)
    python3 -m pytest tests/test_sync_files.py  # 有 pytest 时也能收集

只依赖标准库:三方判定规则是同步不丢数据的关键,不能因为缺依赖就跑不了。

覆盖的核心回归:仓库侧的改动/删除**不能被本地旧副本盖掉**。
旧实现里 push 无条件「本地覆盖仓库」,于是
  - 仓库侧改过的文件被降级成 .conflict-* 备份;
  - 仓库侧删掉的文件,下次 push 会被本地副本复活。
"""
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))

import sync_files  # noqa: E402


@contextmanager
def two_dirs():
    """一个 (本地, 仓库) 目录对,退出时清理。"""
    base = tempfile.mkdtemp(prefix="syncfiles-test-")
    try:
        src, dst = os.path.join(base, "local"), os.path.join(base, "repo")
        os.makedirs(src)
        os.makedirs(dst)
        yield src, dst
    finally:
        shutil.rmtree(base, ignore_errors=True)


def write(d, name, text):
    p = os.path.join(d, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def read(d, name):
    p = os.path.join(d, name)
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8") as f:
        return f.read()


def run(src, dst, state=None, known=(), dry=False, key="memory/ws"):
    """跑一次 reconcile;state 可传入 dict 复用以模拟多次同步。"""
    st = {} if state is None else state
    return sync_files.reconcile(src, dst, key, st, "TESTHOST", "20260101000000",
                                dry_run=dry, known_paths=frozenset(known))


def seed(src, dst, state, text="v1"):
    """让两侧先一致并记录状态,作为后续变更的基线。"""
    write(src, "a.md", text)
    write(dst, "a.md", text)
    run(src, dst, state)


def changed(counts):
    return sum(v for k, v in counts.items() if k != "skip")


# --- 基线行为 -------------------------------------------------------------

def test_identical_is_noop():
    with two_dirs() as (src, dst):
        state = {}
        seed(src, dst, state)
        assert changed(run(src, dst, state)) == 0


def test_local_new_file_is_pushed():
    with two_dirs() as (src, dst):
        write(src, "new.md", "n")
        assert run(src, dst)["push"] == 1
        assert read(dst, "new.md") == "n"


def test_repo_new_file_is_pulled():
    with two_dirs() as (src, dst):
        write(dst, "new.md", "n")
        assert run(src, dst)["pull"] == 1
        assert read(src, "new.md") == "n"


# --- 核心回归:仓库侧优先 ------------------------------------------------

def test_repo_side_edit_wins_over_stale_local():
    """仓库侧改了、本地没动 → 仓库版胜出,且不产生备份(本地侧无改动可丢)。"""
    with two_dirs() as (src, dst):
        state = {}
        seed(src, dst, state)
        write(dst, "a.md", "V2-repo")
        counts = run(src, dst, state)
        assert counts["pull"] == 1 and counts["conflict"] == 0
        assert read(src, "a.md") == "V2-repo"
        assert read(dst, "a.md") == "V2-repo"
        assert not [f for f in os.listdir(src) if ".conflict-" in f]


def test_local_side_edit_wins_over_stale_repo():
    with two_dirs() as (src, dst):
        state = {}
        seed(src, dst, state)
        write(src, "a.md", "V2-local")
        assert run(src, dst, state)["push"] == 1
        assert read(dst, "a.md") == "V2-local"


def test_both_sides_edited_conflicts_keeping_both():
    """两侧都改过 → 保留仓库版,本地版另存为 .conflict-*(数据不丢)。"""
    with two_dirs() as (src, dst):
        state = {}
        seed(src, dst, state)
        write(src, "a.md", "L2")
        write(dst, "a.md", "R2")
        assert run(src, dst, state)["conflict"] == 1
        assert read(src, "a.md") == "R2"
        backups = [f for f in os.listdir(src) if ".conflict-" in f]
        assert len(backups) == 1
        assert read(src, backups[0]) == "L2"


# --- 删除传播 -------------------------------------------------------------

def test_repo_side_delete_propagates_to_local():
    with two_dirs() as (src, dst):
        state = {}
        seed(src, dst, state)
        os.remove(os.path.join(dst, "a.md"))
        assert run(src, dst, state)["delete_local"] == 1
        assert not os.path.exists(os.path.join(src, "a.md"))


def test_local_side_delete_propagates_to_repo():
    with two_dirs() as (src, dst):
        state = {}
        seed(src, dst, state)
        os.remove(os.path.join(src, "a.md"))
        assert run(src, dst, state)["delete_repo"] == 1
        assert not os.path.exists(os.path.join(dst, "a.md"))


def test_resurrected_local_copy_is_deleted_when_path_was_in_repo():
    """状态文件还没建立时,「本地有 / 仓库无」不能一律当新增 ——
    若该路径曾经进过仓库,说明是仓库侧删了它,本地这份是残留,应删除而不是推回去。"""
    with two_dirs() as (src, dst):
        write(src, "a.md", "stale")
        counts = run(src, dst, known=("memory/ws/a.md",))
        assert counts["delete_local"] == 1 and counts["push"] == 0
        assert not os.path.exists(os.path.join(src, "a.md"))


def test_genuinely_new_local_file_still_pushed_without_history():
    """从未进过仓库的本地新文件仍要正常 push(别被上一条误伤)。"""
    with two_dirs() as (src, dst):
        write(src, "brand-new.md", "n")
        counts = run(src, dst, known=("memory/ws/a.md",))
        assert counts["push"] == 1
        assert read(dst, "brand-new.md") == "n"


# --- 其它约定 -------------------------------------------------------------

def test_conflict_backups_are_not_synced():
    with two_dirs() as (src, dst):
        write(src, "a.md", "v1")
        write(src, "a.md.conflict-H-1", "bak")
        run(src, dst)
        assert not os.path.exists(os.path.join(dst, "a.md.conflict-H-1"))


def test_subdirectories_are_synced():
    with two_dirs() as (src, dst):
        write(src, "reports/r.md", "r")
        run(src, dst)
        assert read(dst, "reports/r.md") == "r"


def test_dry_run_changes_nothing():
    with two_dirs() as (src, dst):
        write(src, "a.md", "v1")
        run(src, dst, dry=True)
        assert not os.path.exists(os.path.join(dst, "a.md"))


def test_git_file_and_pycache_are_ignored():
    """submodule 布局下 skills/<name>/.git 是文件(gitdir 指针),还可能有 __pycache__;
    两者都不得被同步,否则 ~/.claude/skills 里会出现坏 .git 与 .pyc。"""
    with two_dirs() as (src, dst):
        write(src, "SKILL.md", "x")
        write(src, ".git", "gitdir: ../../.git/modules/memory-sync")
        write(src, "scripts/__pycache__/a.cpython-314.pyc", "bin")
        counts = run(src, dst, {})
        assert os.path.exists(os.path.join(dst, "SKILL.md"))
        assert not os.path.exists(os.path.join(dst, ".git"))
        assert not os.path.exists(os.path.join(dst, "scripts", "__pycache__"))
        assert counts["push"] == 1, counts


def test_multi_slug_state_keys_are_isolated():
    """同一 name 的多个 slug 共用仓库目录:各自状态键必须独立,
    否则后一个 slug 会把前一个 slug 独有的文件判成「仓库侧已删」而删掉。"""
    with two_dirs() as (src1, dst):
        src2 = os.path.join(os.path.dirname(src1), "local2")
        os.makedirs(src2)
        write(src1, "only-s1.md", "x")
        state = {}
        run(src1, dst, state, key="memory/ws/s-1")
        run(src2, dst, state, key="memory/ws/s-2")
        assert os.path.exists(os.path.join(dst, "only-s1.md"))


def main():
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("  PASS: %s" % name)
        except AssertionError as e:
            failed += 1
            print("  FAIL: %s  %s" % (name, e))
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("  ERROR: %s  %r" % (name, e))
    print("\n%d/%d passed" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
