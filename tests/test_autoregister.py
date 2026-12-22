#!/usr/bin/env python3
"""autoregister.py 单元测试。

    python3 tests/test_autoregister.py          # 直接跑(不需要 pytest)
    python3 -m pytest tests/test_autoregister.py  # 有 pytest 时也能收集

只依赖标准库(与 test_sync_files.py 同款约定)。覆盖的回归:scan 出来的未知
工程目录必须能在不改动已有条目的前提下补成独立工作区,且**不许**撞名 ——
两个工作区共用 `memory/<name>/` 会让两边的 MEMORY.md 互相覆盖。
"""
import json
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))

import autoregister  # noqa: E402


@contextmanager
def tree():
    """一个假的 ~/.claude/projects 树,退出时清理。"""
    base = tempfile.mkdtemp(prefix="autoreg-test-")
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def make_project(root, slug, memories=("a.md",), cwds=("D:/work/proj",)):
    """造一个工程目录:memory/<memories> + 若干带 cwd 的会话文件。"""
    mem = os.path.join(root, slug, "memory")
    os.makedirs(mem)
    for name in memories:
        with open(os.path.join(mem, name), "w", encoding="utf-8") as fh:
            fh.write("---\nname: x\ndescription: y\n---\n\n正文\n")
    for i, cwd in enumerate(cwds):
        path = os.path.join(root, slug, "session-%d.jsonl" % i)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "user", "cwd": cwd}) + "\n")
    return os.path.join(root, slug)


def test_derive_name_from_path_tail():
    assert autoregister.derive_name("D:/work/feature/demo-app", "s", set()) == "demo-app"


def test_derive_name_sanitizes_and_falls_back_on_collision():
    # 路径末段含空格/中文 → 净化;撞名 → 退回 slug(slug 唯一)
    assert autoregister.derive_name("D:/Download/My Tool 1.0", "s", set()) == "My-Tool-1.0"
    assert autoregister.derive_name("D:/work/proj", "d--work-proj", {"proj"}) == "d--work-proj"


def test_derive_name_makes_final_name_unique():
    # 连 slug 都撞(理论上不该发生)时仍要保证唯一,否则两个 slug 会共用仓库目录
    assert autoregister.derive_name("", "dup", {"dup"}) == "dup-2"


def test_derive_name_without_local_path_uses_slug():
    assert autoregister.derive_name("", "d--work-x", set()) == "d--work-x"


def test_project_cwd_takes_most_common():
    with tree() as base:
        proj = make_project(base, "s", cwds=("D:/work/proj/sub", "D:/work/proj", "D:/work/proj"))
        assert autoregister.project_cwd(proj) == "D:/work/proj"


def test_project_cwd_normalizes_backslashes():
    with tree() as base:
        proj = make_project(base, "s", cwds=("D:\\work\\proj\\",))
        assert autoregister.project_cwd(proj) == "D:/work/proj"


def test_project_cwd_empty_without_sessions():
    with tree() as base:
        proj = make_project(base, "s", cwds=())
        assert autoregister.project_cwd(proj) == ""


def test_build_entries_adds_unknown_project():
    with tree() as base:
        make_project(base, "d--work-demo-project", cwds=("D:/work/demo_project",))
        added = autoregister.build_entries(base, {"workspaces": []})
        assert added == [{"name": "demo_project",
                          "slugs": ["d--work-demo-project"],
                          "localPaths": ["D:/work/demo_project"]}]


def test_build_entries_skips_known_and_skip_slugs():
    with tree() as base:
        make_project(base, "known")
        make_project(base, "banned")
        manifest = {"workspaces": [{"name": "w", "slugs": ["known"], "localPaths": ["D:/w"]}],
                    "skipSlugs": ["banned"]}
        assert autoregister.build_entries(base, manifest) == []


def test_build_entries_skips_project_without_memories():
    with tree() as base:
        os.makedirs(os.path.join(base, "empty", "memory"))
        make_project(base, "only-backups", memories=("a.md.conflict-h-20260101",))
        manifest = {"workspaces": []}
        # 空目录与只剩冲突备份的目录都不该登记(否则会凭空多出一堆空工作区)
        assert autoregister.build_entries(base, manifest) == []


def test_build_entries_does_not_mutate_manifest():
    with tree() as base:
        make_project(base, "s")
        manifest = {"workspaces": []}
        autoregister.build_entries(base, manifest)
        assert manifest["workspaces"] == []


def test_build_entries_is_idempotent():
    with tree() as base:
        make_project(base, "d--work-demo-project", cwds=("D:/work/demo_project",))
        manifest = {"workspaces": []}
        manifest["workspaces"].extend(autoregister.build_entries(base, manifest))
        # 第二遍:条目已在 manifest 里 → 不再重复补
        assert autoregister.build_entries(base, manifest) == []


def test_write_manifest_preserves_crlf_and_unicode():
    with tree() as base:
        path = os.path.join(base, "manifest.json")
        with open(path, "wb") as fh:
            fh.write('{\r\n  "workspaces": []\r\n}'.encode("utf-8"))
        data = {"workspaces": [{"name": "demo-ws", "slugs": ["D-----demo-ws"],
                                "localPaths": ["D:/文档/demo-ws"]}]}
        autoregister.write_manifest(path, data, autoregister.read_newline(path))
        with open(path, "rb") as fh:
            raw = fh.read()
        assert b"\r\n" in raw and b"D:/\xe6\x96\x87\xe6\xa1\xa3/demo-ws" in raw
        assert not raw.replace(b"\r\n", b"").count(b"\n")


def test_default_projects_honors_env_override():
    # 测试/多机场景靠这个变量把 PROJECTS 指到别处,漏了就变成去扫真实 ~/.claude
    old = os.environ.get("CLAUDE_PROJECTS_DIR")
    try:
        os.environ["CLAUDE_PROJECTS_DIR"] = "D:/fake/projects"
        assert autoregister.default_projects() == "D:/fake/projects"
    finally:
        if old is None:
            del os.environ["CLAUDE_PROJECTS_DIR"]
        else:
            os.environ["CLAUDE_PROJECTS_DIR"] = old


def test_local_path_is_sibling_of_shared():
    # 平台无关比较:Windows 下 abspath 会把 / 规范成 \(断言字面量会假失败)
    got = autoregister.manifest_io.local_path("D:/r/manifest.json")
    assert os.path.basename(got) == "manifest.local.json"
    assert os.path.dirname(got) == os.path.dirname(os.path.abspath("D:/r/manifest.json"))


def test_load_merges_shared_and_local():
    with tree() as base:
        shared = os.path.join(base, "manifest.json")
        local = os.path.join(base, "manifest.local.json")
        with open(shared, "w", encoding="utf-8") as fh:
            json.dump({"workspaces": [{"name": "a", "slugs": ["s-a"], "localPaths": ["D:/a"]}]}, fh)
        with open(local, "w", encoding="utf-8") as fh:
            json.dump({"workspaces": [{"name": "b", "slugs": ["s-b"], "localPaths": ["D:/b"]}],
                       "skipSlugs": ["s-skip"]}, fh)
        merged = autoregister.manifest_io.load(shared)
        assert [w["name"] for w in merged["workspaces"]] == ["a", "b"]
        assert merged["skipSlugs"] == ["s-skip"]


def test_load_missing_local_is_fine():
    with tree() as base:
        shared = os.path.join(base, "manifest.json")
        with open(shared, "w", encoding="utf-8") as fh:
            fh.write('{"workspaces": []}')
        assert autoregister.manifest_io.load(shared) == {"workspaces": [], "skipSlugs": []}


def test_main_writes_local_file_only():
    """自动补的条目只能落在本机册:共享册一旦被自动改,两台机器一 merge 就冲突。"""
    with tree() as base:
        projects = os.path.join(base, "projects")
        make_project(projects, "d--work-demo-project", cwds=("D:/work/demo_project",))
        shared = os.path.join(base, "manifest.json")
        with open(shared, "w", encoding="utf-8") as fh:
            fh.write('{\n  "workspaces": []\n}\n')
        with open(shared, "rb") as fh:
            before = fh.read()
        argv = sys.argv
        sys.argv = ["autoregister.py", "--manifest", shared, "--projects", projects]
        try:
            assert autoregister.main() == 0
        finally:
            sys.argv = argv
        with open(shared, "rb") as fh:
            assert fh.read() == before, "共享册被改了"
        local = autoregister.manifest_io.local_path(shared)
        with open(local, encoding="utf-8") as fh:
            added = json.load(fh)["workspaces"]
        assert [w["name"] for w in added] == ["demo_project"]
        assert added[0]["slugs"] == ["d--work-demo-project"]
        # 幂等:再跑一次不会重复补(本机册已被 merged_view 看见)
        sys.argv = ["autoregister.py", "--manifest", shared, "--projects", projects]
        try:
            assert autoregister.main() == 0
        finally:
            sys.argv = argv
        with open(local, encoding="utf-8") as fh:
            assert len(json.load(fh)["workspaces"]) == 1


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
