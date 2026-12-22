---
name: memory-sync
description: Sync, view, and maintain a Git-backed agent memory repository across Claude Code workspaces and machines. Use when the user says "remember this", "sync memory", "show my memory", "where is memory stored", or when a session produces durable findings (architecture decisions, pitfalls, project conventions) worth keeping across sessions or machines. 触发词: 记忆、memory、sync、agent-memory、memory-sync.
---

# memory-sync

Claude Code 的持久记忆自动同步到 Git 仓库,每个工作区独立目录。本 skill 包含同步脚本、hooks 模板、跨厂商桥接脚本与测试,可作为独立 skill 使用,也可以作为 git submodule 挂到任意记忆仓库下。

## 机制(无需手动执行的部分)

- 记忆文件:`~/.claude/projects/<slug>/memory/*.md`,每工作区独立
- Hook 自动同步:会话开始 SessionStart → pull;每次交互结束 Stop → push;退出前 SessionEnd → push
- 仓库路径(按机器不同,下文用 `<仓库根>` 代指):通过环境变量 `AGENT_MEMORY_DIR` 指定;未指定时脚本会从 skill 所在目录向上查找包含 `manifest.json` 的目录
- 多机器:任何机器 push 后,其他机器下次会话开始自动 pull 回填
- 同步范围:`memory/` + `skills/manifest.txt` 清单里的 skill(如果存在)
- 自动更新:若以 submodule 挂在记忆仓库 `skills/memory-sync`,`sync.sh pull/push` 会先执行 `git submodule update --remote` 跟踪本 skill 仓库默认分支最新提交(失败时保留当前版本)
- 本 skill 的脚本目录:`<skill-dir>/scripts/`(下文命令中的 `<skill-dir>` 指本 skill 根目录;如果记忆仓库里保留了 `scripts/` 入口包装脚本,也可以直接使用 `<仓库根>/scripts/`)

## 何时主动使用本 skill

1. 用户明确要求:记住某事 / 查看记忆 / 立即同步
2. 会话中发现值得长期保留的信息,主动建议写入记忆(征得用户同意后执行)
3. hook 同步失败(日志出现 `[memory-sync] ERROR`)时手动重试;症状诡异(冲突解不掉、reflog 反复 reset、`*.conflict-*` 堆积)见「同步故障排障」

## 操作步骤

### 写入一条记忆

1. 确定所属工作区 slug:当前会话的 `~/.claude/projects/<当前slug>/memory/`
2. 写 `<kebab-case-主题>.md`,frontmatter 格式:
```markdown
---
name: <short-kebab-slug>
description: <一句话,检索时判断相关性>
metadata:
  type: user | feedback | project | reference
---
<记忆正文;feedback/project 类型追加 **Why:** 与 **How to apply:** 行>
```
3. 在 `MEMORY.md` 索引文件追加一行指针。行尾按「知识库晋升」一节的判据决定是否加 `vault:candidate` 标记
4. 触发同步:`bash "<skill-dir>/scripts/sync.sh" push`(hook 也会自动做)

### ⚠ 写了文件却没进索引 = 这条记忆等于不存在

`session-context.py`(SessionStart 注入)与 `render-agents.py`(写进各工作区 `AGENTS.md`)
**都只读 `MEMORY.md`**。没进索引的 `.md` 文件不会被任何 agent 看到,只能靠 grep 撞见。
写完务必补索引行。

### 恢复未进索引的记忆

```bash
python3 "<skill-dir>/scripts/vault_candidates.py" --orphans   # 列出「有文件但没索引行」的记忆
```

### 手动同步

- `bash "<skill-dir>/scripts/sync.sh" push` / `pull` / `status`
- `bash "<skill-dir>/scripts/sync.sh" agents`:生成各工作区 AGENTS.md 记忆块(可加 `--dry-run`、`--only <工作区名>`)
- `bash "<skill-dir>/scripts/sync.sh" context`:调试 SessionStart 会注入的记忆提示
- `bash "<skill-dir>/scripts/sync.sh" autoregister`:把未登记的工程目录补进 manifest(可加 `--dry-run`)

### 查看记忆

- 状态:`bash "<skill-dir>/scripts/sync.sh" status`
- 读某工作区记忆:先看 `<仓库根>/memory/<工作区名>/MEMORY.md` 索引,再 grep 该目录

## 同步故障排障(静默停同步的识别)

hook 成功时不打印任何东西,**失败可能只是"看起来在同步"**。

**症状签名**(看一眼就能认出来):

- SessionStart hook 输出里有 `! [rejected] main -> main (non-fast-forward)` 和
  `cannot do a partial commit during a merge`,后面跟着 merge 冲突回显,
  但 `git status` 却是 `nothing to commit, working tree clean`(合并又被 abort 了)
- `git reflog` 反复出现 `reset: moving to HEAD`
- `memory/<ws>/` 下堆出一片 `*.conflict-<host>-<时间戳>`(被 .gitignore 挡着,从 git 侧看不出来)

**一分钟自查**:

```bash
git -C <仓库根> log --oneline origin/main | grep -c "$(hostname)"   # 本机最后一次推送停在什么时候
ls <仓库根>/memory/*/*.conflict-* 2>/dev/null | wc -l                # 冲突备份是否在堆积
```

**已知两个根因(均已修复)**:

1. `resolve_conflicts()` 结尾用 `git commit -- <冲突文件>` **限定路径**提交 —— merge 状态下 git 直接拒绝
   (`fatal: cannot do a partial commit during a merge`)→ 冲突永远解不掉,只剩备份文件。
   修法:去掉 pathspec,提交整个索引(合并状态下生成的正是那个 merge commit)。
2. 脚本硬编码 `main`,而工作副本被人切到特性分支后没切回来 → `git merge origin/main` 合进了特性分支、
   `git push origin main` 推的是停在旧位置的本地 main,被远端拒。
   修法:`ensure_branch()`(合并/push 前确保在 `main`,切不动就 die),分支名统一走 `BRANCH`
   (可用 `AGENT_MEMORY_BRANCH` 覆盖)。

**改 sync 相关脚本后必须跑端到端测试**:`bash tests/test_sync.sh`(约 4 分钟、16 场景),
它在 HEAD 上全绿,能抓出上面这类回归;只跑 `tests/test_sync_files.py` 看不出来。
新增 `scripts/` 下的脚本要记得加进 test_sync.sh 的复制清单,否则临时克隆里找不到它,测试会整片失败。

**某个工作区没被同步**:`python3 "<skill-dir>/scripts/autoregister.py"` 把「有记忆但没登记」的 slug 增量补进
**本机册** `manifest.local.json`(gitignore,由它生成);共享册 `manifest.json` 只放跨机共识,
往里写本机条目必然多机冲突(端到端测试会挂 20 处断言)。不想被自动收编的 slug 写进
`manifest.json` 顶层 `skipSlugs`。另外**同一工程别挂多个 slug**:它们会抢同一个
`memory/<ws>/MEMORY.md` 路径互相冲掉 —— worktree/子目录应并进主工作区。

## 知识库晋升(vault:candidate)

记忆里**去掉具体项目/环境信息仍然成立**的技术结论,可以被定期晋升到个人知识库
(例如一个 Obsidian vault,路径由使用者自定)。晋升是**聚类合并**的,不是逐条搬运。

判据 —— 写入记忆时顺手判断,是 `candidate` 就在 `MEMORY.md` 索引行尾加标记:

| 判据 | 结论 |
|---|---|
| 协议行为、工具配置、编译链接陷阱、错误码根因、可复用命令序列 | ✅ 加 `vault:candidate` |
| 去掉具体项目/环境/单号后结论仍成立 | ✅ 加 `vault:candidate` |
| 一次性上下文、临时绕过、进度状态、「待查」 | ❌ 不加 |
| 个人偏好、agent 行为约定(`type: feedback`) | ❌ 不加 —— 这类出口是 **skill 或 CLAUDE.md** |

标记写法(在索引行**末尾**,不是 frontmatter —— frontmatter 的 metadata 由 harness 维护,会被覆盖):

```markdown
- [标题](file.md) — 摘要  `vault:candidate`
```

晋升完成后由晋升流程改写为 `` `vault:promoted` → [[笔记名]] ``,不会再被重复采集。

采集(人工查看候选,或晋升任务的第一步):

```bash
python3 "<skill-dir>/scripts/vault_candidates.py" --out candidates.json
```

输出含 `candidates`(带正文)、`orphans`、`stats` 三段。

## skill 归属规则

**一个 skill 只能有一个家**,否则必然出现多代副本同时被加载:

| skill 类型 | 家 |
|---|---|
| 可复用的工作流/工具(个人自建) | 独立的 skills 仓库或 plugin marketplace |
| 服务本记忆仓库自身(如本 skill) | 本 skill 仓库,或作为 submodule 挂在记忆仓库 `skills/` 下 |
| 插件提供的 | **插件 cache**,不要手工拷进 `~/.claude/skills/` |

`~/.claude/skills/` 下只应有**符号链接**与 `manifest.txt` 清单里的实体目录。
不要把 skill 就地改在 `~/.claude/skills/<name>/`:普通目录会被下次 push 用本地版本覆盖仓库版本;
符号链接会被同步跳过。

判断两个 skill 是否重复,不看名字像不像,看 **description 的触发词是否互斥** ——
重叠就合并,子流程拆进 `reference/`,而不是拆成多个 skill。

## 跨厂商与个人 skill

- **跨厂商桥接**:每个工作区 localPath 下会生成 `AGENTS.md` 标记块(记忆索引 + 写入约定),Codex / GitHub Copilot / Cursor 等自动读取;
  非 Claude agent 直接读写仓库 `memory/<工作区名>/`(md 文件 + MEMORY.md),下次同步自动回填到各 agent 记忆目录
- 某工作区不生成:manifest 该条目加 `"agentsMd": false`
- **个人自建 skill** 维护在独立的 skills 仓库,经 plugin marketplace 分发;本机 `~/.claude/skills/<name>` 是指向该仓库克隆的符号链接,
  改 skill = 改那个仓库 → commit/push;其他机器按 marketplace 安装
- ⚠ 不要把 skill 就地改在 `~/.claude/skills/<name>/`:普通目录会被下次 push 用本地版本覆盖仓库版本;符号链接会被同步跳过

### 恢复(新机器)

1. clone 记忆仓库(如果 skill 以 submodule 形式挂载,使用 `git clone --recurse-submodules` 或在 clone 后执行 `git submodule update --init --recursive`)
2. 安装 hooks:`python3 "<skill-dir>/scripts/merge-hooks.py"`(未设置 `AGENT_MEMORY_DIR` 时需确保脚本能从记忆仓库内被调用)
3. `bash "<skill-dir>/scripts/sync.sh" pull`:回填记忆 + 自动安装清单里的 skill
4. 个人 skill 按对应 marketplace 安装
