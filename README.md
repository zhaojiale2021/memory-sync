# memory-sync

一个面向 Claude Code 的 [Agent Skill](https://github.com/anthropics/skills):把各工作区的持久记忆通过 Git 仓库在多会话、多机器、多 agent CLI 之间同步。

- **双向三方同步**:按「上次同步状态」判定本地/仓库哪侧改过,删除可传播,真冲突保留双方
- **自动 hooks**:SessionStart `pull`,Stop / SessionEnd `push`
- **工作区自动登记**:扫描 `~/.claude/projects/*/memory/`,未登记的工程目录自动补进本机 `manifest.local.json`
- **跨厂商桥接**:把记忆索引写入各工作区 `AGENTS.md` 标记块,Codex / GitHub Copilot / Cursor 等也能读取
- **SessionStart 提醒**:会话开始注入轻量记忆提示
- **知识库晋升候选**:按 `vault:candidate` 标记采集可复用的技术结论

## 目录结构

```
SKILL.md                  # 技能入口(Agent Skill 标准格式)
hooks/hooks.json          # hooks 模板({REPO}/{SKILL}/{BASH}/{PY} 占位符)
scripts/sync.sh           # pull/push/status/agents/context/promote/autoregister
scripts/sync_files.py     # 单目录对的三方同步判定
scripts/manifest_io.py    # 共享册 manifest.json + 本机册 manifest.local.json
scripts/autoregister.py   # 未登记工程目录自动补条目
scripts/render-agents.py  # 各工作区 AGENTS.md 记忆块
scripts/session-context.py# SessionStart 记忆提醒
scripts/vault_candidates.py # vault:candidate 采集 / 孤儿索引检查
scripts/merge-hooks.py    # hooks 合并进 ~/.claude/settings.json
scripts/build-manifest.sh # 扫描本地项目生成 manifest 初稿
scripts/repo_paths.py     # 记忆仓库根目录定位
tests/                    # 端到端与单元测试(纯标准库,不需要 pytest)
```

## 使用方式

### 方式 A:作为记忆仓库的 submodule(推荐)

把本仓库挂到记忆仓库的 `skills/memory-sync`:

```bash
git -C <memory-repo> submodule add https://github.com/<owner>/memory-sync.git skills/memory-sync
git -C <memory-repo> submodule update --init --recursive
```

记忆仓库至少需要:

```json
// manifest.json
{
  "workspaces": [
    { "name": "demo", "slugs": ["demo-slug"], "localPaths": ["/path/to/project"] }
  ]
}
```

以及 `memory/<name>/MEMORY.md`。然后:

```bash
python3 <memory-repo>/skills/memory-sync/scripts/merge-hooks.py
bash <memory-repo>/skills/memory-sync/scripts/sync.sh pull
```

脚本会自动从 `skills/memory-sync/scripts/` 向上找到含 `manifest.json` 的记忆仓库根目录。
submodule 模式下,`sync.sh pull/push` 每次同步前会执行
`git submodule update --remote -- skills/memory-sync`,自动跟踪本仓库默认分支最新提交
(离线或失败时保留当前版本并记录日志)。

### 方式 B:独立安装到 `~/.claude/skills/`

```bash
git clone https://github.com/<owner>/memory-sync.git ~/.claude/skills/memory-sync
AGENT_MEMORY_DIR=<memory-repo> python3 ~/.claude/skills/memory-sync/scripts/merge-hooks.py
AGENT_MEMORY_DIR=<memory-repo> bash ~/.claude/skills/memory-sync/scripts/sync.sh pull
```

独立安装时 skill 不在记忆仓库目录下,需要通过 `AGENT_MEMORY_DIR` 指定记忆仓库根目录
(或在 `~/.claude/settings.json` 的 `env` 中设置)。`merge-hooks.py` 会把 hooks 模板中的
路径与占位符渲染成本机绝对路径并合并进 `~/.claude/settings.json`(写前备份 `settings.json.bak`)。

## 环境变量

| 变量 | 说明 |
|---|---|
| `AGENT_MEMORY_DIR` | 记忆仓库根目录(未设置时自动向上查找 `manifest.json`) |
| `MANIFEST_PATH` | `manifest.json` 路径(默认 `<仓库根>/manifest.json`) |
| `CLAUDE_PROJECTS_DIR` | Claude Code 工程目录(默认 `~/.claude/projects`) |
| `LOCAL_SKILLS_DIR` | 本地 skill 目录(默认 `~/.claude/skills`) |
| `SKILLS_MANIFEST_PATH` | skill 清单路径(默认 `<仓库根>/skills/manifest.txt`) |
| `AGENT_MEMORY_BRANCH` | 同步分支(默认 `main`) |
| `SYNC_STATE_PATH` | 三方同步状态文件(默认 `<仓库根>/.git/agent-memory-sync-state.json`) |
| `SETTINGS_PATH` | 合并 hooks 的目标文件(默认 `~/.claude/settings.json`) |

## 测试

```bash
bash tests/test_sync.sh            # 端到端:临时 file:// 远端 + 机器A/B 两个克隆,不碰真实数据
python3 tests/test_sync_files.py   # 三方同步判定单元测试
python3 tests/test_autoregister.py # 自动补工作区单元测试
```

## 许可

MIT,见 [LICENSE](LICENSE)。
