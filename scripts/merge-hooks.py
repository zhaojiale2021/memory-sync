#!/usr/bin/env python3
"""把 hooks 模板合并进 ~/.claude/settings.json。

- 按事件合并:保留既有 hooks,仅追加/替换 memory-sync 自己的(按脚本名识别)
- 原子写(os.replace)+ 写前自动备份 settings.json.bak + 结构校验
- hooks 模板中的 {REPO}/{SKILL}/{BASH}/{PY} 占位符替换为本机实际路径
- 模板优先取 <记忆仓库>/hooks/hooks.json;没有时回退到本 skill 的 hooks/hooks.json
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import repo_paths  # noqa: E402

REPO = repo_paths.find_repo_dir()
SKILL = repo_paths.skill_dir()
REPO_WIN = REPO.replace(os.sep, "/")
SKILL_WIN = SKILL.replace(os.sep, "/")
SETTINGS = os.path.expanduser(os.environ.get("SETTINGS_PATH", "~/.claude/settings.json"))
_REPO_HOOKS = os.path.join(REPO, "hooks", "hooks.json")
_SKILL_HOOKS = os.path.join(SKILL, "hooks", "hooks.json")
HOOKS_DEF = _REPO_HOOKS if os.path.isfile(_REPO_HOOKS) else _SKILL_HOOKS

# 按平台选择 hook 解释器:Windows 用 Git-for-Windows bash.exe;其它(Linux/macOS)用 /usr/bin/bash
if os.name == "nt":
    BASH = "C:/Program Files/Git/bin/bash.exe"
    PY = "py"
else:
    BASH = shutil.which("bash") or "/usr/bin/bash"
    PY = shutil.which("python3") or "python3"

# 本 skill 的 hook 脚本识别标记(重新安装时据此移除旧条目,避免重复累积)
OWN_MARKERS = ("sync.sh", "session-context.py")

# 结构校验
if not os.path.exists(SETTINGS):
    sys.exit(f"ERROR: settings 不存在: {SETTINGS}")
if not os.path.isfile(HOOKS_DEF):
    sys.exit(f"ERROR: hooks 模板不存在: {_REPO_HOOKS} / {_SKILL_HOOKS}")
with open(HOOKS_DEF, encoding="utf-8") as f:
    hookdef = json.load(f)
if not isinstance(hookdef, dict) or "hooks" not in hookdef:
    sys.exit("ERROR: hooks.json 结构非法(缺少顶层 hooks 键)")

with open(SETTINGS, encoding="utf-8") as f:
    data = json.load(f)

# 写前备份
bak = SETTINGS + ".bak"
shutil.copy2(SETTINGS, bak)

existing = data.get("hooks") or {}
for event, new_hooks in hookdef["hooks"].items():
    # 序列化替换占位符
    rendered = json.loads(
        json.dumps(new_hooks)
        .replace("{REPO}", REPO_WIN)
        .replace("{SKILL}", SKILL_WIN)
        .replace("{BASH}", BASH)
        .replace("{PY}", PY)
    )
    old = existing.get(event) or []
    # 过滤掉既有 memory-sync 自己的 hook(按脚本名识别),保留其他
    kept = [h for h in old if not any(m in json.dumps(h) for m in OWN_MARKERS)]
    existing[event] = kept + rendered
data["hooks"] = existing

# 原子写(Windows 上被其他进程短暂占用时 os.replace 会抛 PermissionError,重试几次)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(SETTINGS), suffix=".tmp")
with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)
    f.write("\n")
import time as _time
for _i in range(5):
    try:
        os.replace(tmp, SETTINGS)
        break
    except PermissionError:
        if _i == 4:
            os.unlink(tmp)
            sys.exit("ERROR: settings.json 被占用,多次尝试替换失败,已放弃(未改动原文件)")
        _time.sleep(0.5)
print(f"hooks merged into {SETTINGS} (backup at {bak})")
