#!/usr/bin/env python3
"""读取 manifest:共享的清单一册 + 本机自动补的那一册。

- `manifest.json` —— **跨机器共享**的策划清单:人工核对过 name/localPath,入库,会被
  别的机器合并。不要让它随本机目录布局漂移,否则两台机器各自往文件末尾追加一条就冲突。
- `manifest.local.json` —— **本机自动补的**条目(scripts/autoregister.py 写,gitignore 掉)。
  自动条目按本机 ~/.claude/projects 的目录反推,天生只对本机有意义,因此不参与 git 合并。

两个文件的 schema 完全一致;本模块把两者的 workspaces 拼起来给消费方
(sync.sh / session-context.py / render-agents.py),消费方不必知道有两册。

    python manifest_io.py <manifest.json>     # 打印 name<TAB>slug<TAB>localPath(给 sync.sh)
"""
import json
import os
import sys


def local_path(manifest_path):
    """本机册的路径:与共享册同目录(localPaths 为空时仍要有确定位置)。"""
    return os.path.join(os.path.dirname(os.path.abspath(manifest_path)), "manifest.local.json")


def read_one(path):
    """读单个 manifest;不存在/坏了都当空(自动册缺失是常态)。"""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {"workspaces": [], "skipSlugs": []}
    if not isinstance(data, dict):
        return {"workspaces": [], "skipSlugs": []}
    data.setdefault("workspaces", [])
    data.setdefault("skipSlugs", [])
    return data


def load(manifest_path):
    """共享册 + 本机册合并视图。同名 slug 以共享册为准(共享册是人工核对的)。"""
    shared = read_one(manifest_path)
    local = read_one(local_path(manifest_path))
    seen = set()
    workspaces = []
    for ws in shared["workspaces"] + local["workspaces"]:
        slugs = ws.get("slugs") or ([ws["slug"]] if ws.get("slug") else [])
        if any(s in seen for s in slugs):
            continue
        seen.update(slugs)
        workspaces.append(ws)
    return {"workspaces": workspaces,
            "skipSlugs": list(shared["skipSlugs"]) + list(local["skipSlugs"])}


def slug_local_path_pairs(workspaces):
    """展开成 (name, slug, localPath) —— 兼容 slugs 数组(新)与 slug 单值(旧)。"""
    for ws in workspaces:
        if "slugs" in ws:
            slugs = ws["slugs"]
            paths = ws.get("localPaths") or [""] * len(slugs)
        elif "slug" in ws:
            slugs, paths = [ws["slug"]], [ws.get("localPath", "")]
        else:
            sys.stderr.write("[memory-sync] manifest 工作区 %s 缺少 slug/slugs,跳过\n"
                             % ws.get("name"))
            continue
        if len(paths) != len(slugs):
            sys.exit("[memory-sync] ERROR: manifest 工作区 %s 的 slugs/localPaths 长度不一致(%d vs %d)"
                     % (ws.get("name"), len(slugs), len(paths)))
        for slug, path in zip(slugs, paths):
            yield ws.get("name", ""), slug, path or ""


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("用法: manifest_io.py <manifest.json>\n")
        return 2
    for name, slug, path in slug_local_path_pairs(load(argv[1])["workspaces"]):
        print("%s\t%s\t%s" % (name, slug, path))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
