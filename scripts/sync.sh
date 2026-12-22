#!/usr/bin/env bash
# memory-sync 同步脚本(pull/push/status/agents/context/promote/autoregister)
# 用法: sync.sh {pull|push|status|agents|context|promote|autoregister}
set -u

# --- 平台检测 ---
# Windows(msys/cygwin)需要把 Git-for-Windows 工具挂进 PATH;Linux/macOS 原生 PATH 即可
case "$OSTYPE" in
  msys|cygwin|win32)
    GITBIN="/c/Program Files/Git"
    export PATH="$GITBIN/cmd:$GITBIN/usr/bin:$GITBIN/bin:/c/Windows:$PATH"
    PY="py"
    ;;
  *)
    PY="python3"
    ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"

# 定位记忆仓库根目录:AGENT_MEMORY_DIR → 向上找 manifest.json → 旧布局(scripts/ 上一级)
find_repo_dir() {
  if [ -n "${AGENT_MEMORY_DIR:-}" ]; then
    printf '%s\n' "$AGENT_MEMORY_DIR"
    return 0
  fi
  local d="$SCRIPT_DIR" parent
  while [ -n "$d" ] && [ "$d" != "/" ] && [ "$d" != "." ]; do
    if [ -f "$d/manifest.json" ]; then
      printf '%s\n' "$d"
      return 0
    fi
    parent="$(dirname "$d")"
    [ "$parent" = "$d" ] && break
    d="$parent"
  done
  dirname "$SCRIPT_DIR"
}

REPO_DIR="$(find_repo_dir)"
MANIFEST="${MANIFEST_PATH:-$REPO_DIR/manifest.json}"
CLAUDE_PROJECTS="${CLAUDE_PROJECTS_DIR:-$HOME/.claude/projects}"
SKILLS_MANIFEST="${SKILLS_MANIFEST_PATH:-$REPO_DIR/skills/manifest.txt}"
LOCAL_SKILLS="${LOCAL_SKILLS_DIR:-$HOME/.claude/skills}"
# 同步固定作用于这条分支(合并基准与 push 目标,见 ensure_branch)
BRANCH="${AGENT_MEMORY_BRANCH:-main}"
HOSTNAME="$(hostname)"
# 三方同步状态(机器本地):记录每个文件「上次同步后」的内容哈希,
# 用来判断某侧是否自上次同步以来被改过。放在 .git 下 → 不进版本库,git reset --hard 也不动它
SYNC_STATE="${SYNC_STATE_PATH:-$REPO_DIR/.git/agent-memory-sync-state.json}"
KNOWN_PATHS=""   # build_known_paths 填充;失败则退化为仅靠状态文件判定

# 子脚本与本脚本位于同一目录;统一把解析出的仓库根传给 Python 子脚本
export AGENT_MEMORY_DIR="$REPO_DIR"
export MANIFEST_PATH="$MANIFEST"

# log/die 走 stderr(避免 process substitution 里 echo 污染调用方 stdout,也便于 hooks 捕获)
log() { echo "[memory-sync] $*" >&2; }
die() { echo "[memory-sync] ERROR: $*" >&2; exit 1; }

# 同步必须发生在 BRANCH 上:合并基准是 origin/$BRANCH、push 目标也是它。
# 历史上工作副本被人切到特性分支后本脚本仍按 main 操作 —— 合并落到特性分支、
# push 推的是停在旧位置的本地 main(被远端拒),本机记忆静默停止上行好几天。
# 发现不在 BRANCH 就切回去,切不动(工作区脏)则直接报错,不静默降级。
ensure_branch() {
  local cur
  cur="$(git -C "$REPO_DIR" symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
  [ "$cur" = "$BRANCH" ] && return 0
  log "当前分支为 ${cur:-detached HEAD},同步固定作用于 $BRANCH → 切回 $BRANCH"
  git -C "$REPO_DIR" checkout "$BRANCH" >/dev/null 2>&1 \
    || die "无法切回 $BRANCH(工作区可能有未提交改动),请手动处理后重试"
}

# 自动跟踪公开 memory-sync 仓库最新版本:若 skills/memory-sync 是 submodule,
# 在 pull/push 开始时更新到远端默认分支最新提交。失败不阻断同步(离线或公开仓库
# 不可用时保留当前版本,并尽量对齐 superproject 记录的指针,避免后续 git add 回退)。
update_skill_submodule() {
  git -C "$REPO_DIR" ls-files --stage -- skills/memory-sync 2>/dev/null \
    | grep -q '^160000 ' || return 0
  local out
  if out="$(git -C "$REPO_DIR" submodule update --remote -- skills/memory-sync 2>&1)"; then
    log "已更新 skills/memory-sync submodule 到公开仓库最新"
  else
    log "更新 skills/memory-sync submodule 失败(保留当前版本):$out"
    git -C "$REPO_DIR" submodule update --init -- skills/memory-sync >/dev/null 2>&1 || true
  fi
}

# 未登记的 claude 工程目录补进 manifest(见 scripts/autoregister.py):claude 按 cwd
# 建工程目录,manifest 只枚举已知 slug —— 子目录工程里起的会话记忆会静默不同步。
# 幂等;失败不阻断同步(下次再补)。
autoregister() {
  "$PY" "$SCRIPT_DIR/autoregister.py" \
    || log "autoregister 失败,本次不补工作区(可手动跑 autoregister.py 查看原因)"
}

# 同步要提交的路径 = 记忆 + skill。manifest 不进:自动补的条目落在本机册
# manifest.local.json(gitignore 掉),共享册 manifest.json 只由人工改动提交 ——
# 否则两台机器各自往文件末尾追加条目,一 merge 就冲突。
# 不存在的路径不能进 pathspec,否则 git add 报错,所以逐个收存在的。
sync_paths() {
  SYNC_PATHS=()
  [ -d memory ] && SYNC_PATHS+=(memory)
  [ -d skills ] && SYNC_PATHS+=(skills)
}

# 暂存 + 提交同步范围内的路径。已提交返回 0,无变更返回 1(add/commit 失败直接 die)
commit_sync_paths() {
  sync_paths
  [ "${#SYNC_PATHS[@]}" -eq 0 ] && return 1
  # 先 add 再判断,避免 untracked 文件被 diff 漏掉
  if ! git add "${SYNC_PATHS[@]}"; then
    die "git add 失败(可能有其他 git 进程占用,删除 .git/index.lock 后重试)"
  fi
  git diff --cached --quiet -- "${SYNC_PATHS[@]}" && return 1
  git commit -q -m "$1" -- "${SYNC_PATHS[@]}" || die "commit 失败(检查 git 身份配置)"
  return 0
}

# 双向对齐一个目录对(本地 ↔ 仓库)。方向由 scripts/sync_files.py 按三方状态判定,
# 不再无条件「谁调用谁覆盖」—— 否则仓库侧的改动会被本地旧副本盖掉,删除也不会传播。
# 用法: reconcile_dir <本地目录> <仓库目录> <状态键前缀> <日志标签> [额外参数...]
reconcile_dir() {
  local src="$1" dst="$2" key="$3" label="$4"; shift 4
  local extra=()
  # 仓库相对前缀(= key 去掉 slug 段)与「历史上出现过的路径」清单,用于区分
  # 「本地新增」与「仓库侧删除后本地残留」—— 后者不该被推回去
  local repo_key="${key%/*}"
  [ -n "$KNOWN_PATHS" ] && extra+=(--known-paths "$KNOWN_PATHS" --repo-key "$repo_key")
  "$PY" "$SCRIPT_DIR/sync_files.py" \
    --state "$SYNC_STATE" --src "$src" --dst "$dst" --key "$key" \
    --host "$HOSTNAME" --label "$label" "${extra[@]}" "$@"
}

# 生成「曾经进过仓库的路径」清单(每次同步重建一次)。git 历史是判断某文件
# 「本来就该在仓库里」的权威依据,与状态文件互为兜底。
# 落在 .git 下:机器本地、不进版本库,也不需要清理临时文件。
build_known_paths() {
  KNOWN_PATHS=""
  local tmp="$REPO_DIR/.git/agent-memory-known-paths.txt"
  if git -C "$REPO_DIR" log --all --name-only --pretty=format: -- memory skills 2>/dev/null \
       | sed '/^[[:space:]]*$/d' | sort -u > "$tmp" 2>/dev/null && [ -s "$tmp" ]; then
    KNOWN_PATHS="$tmp"
  else
    rm -f "$tmp" 2>/dev/null
  fi
}

# 解析 manifest → 每行 name<TAB>slug<TAB>localPath
# 共享册(manifest.json)+ 本机册(manifest.local.json,autoregister 写的)的拼接在 manifest_io 里
read_workspaces() {
  [ -f "$MANIFEST" ] || die "manifest 不存在: $MANIFEST"
  "$PY" "$SCRIPT_DIR/manifest_io.py" "$MANIFEST"
}

# 解析 skills manifest → 每行一个 skill 目录名(# 开头与空行跳过)
# manifest 不存在时警告并跳过 skills 同步,不阻断记忆同步(兼容旧仓库)
read_skills() {
  [ -f "$SKILLS_MANIFEST" ] || { log "skills manifest 不存在,跳过 skills 同步: $SKILLS_MANIFEST"; return 0; }
  grep -vE '^\s*(#|$)' "$SKILLS_MANIFEST" | tr -d '\r'
}

# 生成/更新各工作区 AGENTS.md 记忆块(跨厂商桥接;失败不阻断同步)
render_agents() {
  [ -f "$SCRIPT_DIR/render-agents.py" ] || return 0
  if ! "$PY" "$SCRIPT_DIR/render-agents.py"; then
    log "AGENTS.md 生成失败(不阻断同步;可手动跑 render-agents.py 查看原因)"
  fi
}

cmd_status() {
  cd "$REPO_DIR" || die "无法进入 $REPO_DIR"
  echo "== manifest 工作区 =="
  while IFS=$'\t' read -r name slug localpath; do
    [ -z "$name" ] && continue
    local l="$CLAUDE_PROJECTS/$slug/memory"
    if [ -d "$l" ]; then
      local n; n="$(ls "$l"/*.md 2>/dev/null | grep -c .)"
      echo "  $name  OK ($n 个 md 文件)"
    else
      echo "  $name  (本机无此工作区)"
    fi
  done < <(read_workspaces)
  echo "== skills(manifest 清单) =="
  while read -r name; do
    [ -z "$name" ] && continue
    if [ -L "$LOCAL_SKILLS/$name" ]; then
      echo "  $name  (符号链接,插件安装,不同步)"
      continue
    fi
    if [ -d "$LOCAL_SKILLS/$name" ]; then
      local n; n="$(find "$LOCAL_SKILLS/$name" -type f 2>/dev/null | grep -c .)"
      echo "  $name  OK ($n 个文件)"
    else
      echo "  $name  (本机未安装)"
    fi
  done < <(read_skills)
  echo "== git 状态 =="
  git status -s
  git log --oneline -3
}

cmd_push() {
  cd "$REPO_DIR" || die "无法进入 $REPO_DIR"
  ensure_branch
  update_skill_submodule
  autoregister
  build_known_paths
  # 1. 预合并远端(避免 push 被拒);无网络时 fetch 失败直接跳过
  #    合并失败 = 另一台机器改了同一文件(merge 冲突)→ 中止 push,防止本地版本静默覆盖远端版本
  if git fetch origin -q 2>/dev/null; then
    if git merge --no-edit "origin/$BRANCH" -q 2>/dev/null; then
      log "已合并远端更新"
    else
      git merge --abort 2>/dev/null
      die "远端有冲突性更新(另一台机器改了同一文件),已中止 push;请手动执行 sync.sh pull 处理冲突后再 push"
    fi
  fi
  # 2. 记忆:本地 ↔ 仓库双向对齐(方向由三方状态判定,不是「本地一定赢」)
  #    本地工作区不存在时整个跳过 —— 否则会被误判成「另一侧删光了」而清空仓库副本
  #    状态键带 slug:一个 name 可能对应多个 slug(同一仓库目录的多个本地镜像),
  #    共用键会让后一个 slug 把前一个 slug 独有的文件判成「仓库侧已删」而删掉
  while IFS=$'\t' read -r name slug localpath; do
    [ -z "$name" ] && continue
    local local_mem="$CLAUDE_PROJECTS/$slug/memory"
    if [ ! -d "$local_mem" ]; then log "skip push: $name (本机无此工作区)"; continue; fi
    reconcile_dir "$local_mem" "$REPO_DIR/memory/$name" "memory/$name/$slug" "$name/"
  done < <(read_workspaces)
  # 2.5 skills:同样双向对齐(manifest 列出才同步;符号链接=插件安装的,跳过)
  while read -r name; do
    [ -z "$name" ] && continue
    local src="$LOCAL_SKILLS/$name"
    if [ -L "$src" ]; then log "skip skills push: $name (符号链接,插件安装的 skill 不同步)"; continue; fi
    if [ ! -d "$src" ]; then log "skip skills push: $name (本机未安装)"; continue; fi
    reconcile_dir "$src" "$REPO_DIR/skills/$name" "skills/$name" "skills/$name/"
  done < <(read_skills)
  # 2.8 生成/更新各工作区 AGENTS.md 记忆块(跨厂商桥接,写在工作区而非仓库,不影响 commit)
  render_agents
  # 3. commit(memory/ + skills/;自动补的 manifest 条目在本机册,不入库)
  if commit_sync_paths "记忆/skill: sync from $HOSTNAME $(date +%F)"; then
    log "已提交"
  else
    log "无变更,跳过 commit"
  fi
  # 4. push(失败不致命,下次同步幂等重试)
  local out
  if out="$(git push origin "$BRANCH" 2>&1)"; then
    log "push 成功"
  else
    log "push 失败:$out"
    return 1
  fi
}

cmd_pull() {
  cd "$REPO_DIR" || die "无法进入 $REPO_DIR"
  ensure_branch
  update_skill_submodule
  autoregister
  build_known_paths
  # 1. flush:先提交仓库内副本的未提交改动(即本地 ~/.claude 里上次未 push 的新记忆/skill)
  if commit_sync_paths "记忆/skill: pre-pull flush from $HOSTNAME $(date +%F)"; then
    log "已提交本地新记忆/skill(flush)"
  fi
  # 2. 尽力把本地新记忆推到远端(失败不阻断,回填的冲突备份兜底)
  if ! git push origin "$BRANCH" -q 2>&1; then
    log "flush push 失败(网络或冲突),回填时同名文件将以 .conflict 备份保留本地版本"
  fi
  # 3. 拉取远端并对齐
  if git fetch origin -q 2>/dev/null; then
    # 守卫:下面要动工作树,memory/ skills/ 以外的未提交改动不属于本次同步范围,发现即中止
    local dirty_outside
    dirty_outside="$(git diff HEAD --name-only -- ':!memory' ':!skills' 2>/dev/null)"
    if [ -n "$dirty_outside" ]; then
      die "同步前发现 memory/ 以外的未提交改动,请先 commit 或 stash: $dirty_outside"
    fi
    # 用 merge 而不是 reset --hard:上面 flush 的提交若因网络/冲突没能推上去,
    # reset --hard origin/main 会把它一起抹掉(内容只剩下 reflog)。merge 则保留本地提交再并入远端。
    if git merge --no-edit "origin/$BRANCH" -q 2>/dev/null; then
      log "已对齐远端"
    elif resolve_conflicts "pull"; then
      log "远端有冲突性更新,已保留远端版本(本地版本另存为 .conflict-*)"
    else
      git merge --abort 2>/dev/null
      log "合并远端失败且无冲突文件(可能是网络问题),保留当前本地状态"
    fi
  else
    log "fetch 失败(离线?),回填基于当前本地副本"
  fi
  # 4. 记忆:仓库 ↔ 本地双向对齐(与 push 同一个判定,方向由三方状态决定)
  #    本地工作区不存在时跳过,避免把「本机没有这个工作区」误判成「本地删光了」
  while IFS=$'\t' read -r name slug localpath; do
    [ -z "$name" ] && continue
    local local_mem="$CLAUDE_PROJECTS/$slug/memory"
    local repo_mem="$REPO_DIR/memory/$name"
    if [ ! -d "$repo_mem" ]; then log "skip pull: $name (仓库无此目录)"; continue; fi
    if [ ! -d "$local_mem" ]; then log "skip pull: $name (本机无此工作区)"; continue; fi
    reconcile_dir "$local_mem" "$repo_mem" "memory/$name/$slug" "$name/"
  done < <(read_workspaces)
  # 4.5 skills:同上;本机未安装的先建目录并按全新安装处理(--reset-state),
  #     否则残留状态会把「刚装上、本地还是空的」误判成「本地删光了」而反删仓库
  while read -r name; do
    [ -z "$name" ] && continue
    local repo_skill="$REPO_DIR/skills/$name"
    if [ ! -d "$repo_skill" ]; then log "skip skills pull: $name (仓库无此 skill)"; continue; fi
    local local_skill="$LOCAL_SKILLS/$name"
    if [ -L "$local_skill" ]; then log "skip skills pull: $name (本地是符号链接,插件安装,跳过,避免写入插件缓存)"; continue; fi
    if [ ! -d "$local_skill" ]; then
      mkdir -p "$local_skill"
      log "install skills: $name"
      reconcile_dir "$local_skill" "$repo_skill" "skills/$name" "skills/$name/" --reset-state
    else
      reconcile_dir "$local_skill" "$repo_skill" "skills/$name" "skills/$name/"
    fi
  done < <(read_skills)
  # 5. 生成/更新各工作区 AGENTS.md 记忆块(跨厂商桥接,用刚对齐的仓库副本)
  render_agents
}

# 处理 git 合并/拉取冲突:备份本地版本为 *.conflict-<hostname>-<时间戳>,采用远端版本
resolve_conflicts() {
  local ctx="$1" f
  local conflicts; conflicts="$(git diff --name-only --diff-filter=U)"
  [ -n "$conflicts" ] || { log "$ctx 失败但无冲突文件(可能是网络问题),已跳过冲突处理"; return 1; }
  log "$ctx 冲突,备份本地版本并采用远端版本"
  for f in $conflicts; do
    git show ":2:$f" > "$REPO_DIR/$f.conflict-$HOSTNAME-$(date +%Y%m%d%H%M%S)" 2>/dev/null
    git checkout --theirs -- "$f" && git add "$f"
  done
  # 注意:这里不能用 `git commit -- <paths>` 限定路径 —— 处于 merge 状态时 git 会以
  # "cannot do a partial commit during a merge" 拒绝,提交永远失败 → 调用方于是
  # abort 合并,冲突永远解决不掉、只剩一堆 .conflict-* 备份(历史上就这么静默烂了几天)。
  # 合并状态下提交整个索引才是正确做法(生成的正是那个 merge commit)。
  if ! git commit -q -m "记忆: resolve $ctx conflicts (keep remote)"; then
    log "$ctx 冲突解决提交失败,保留冲突现场,请手动处理"
    return 1
  fi
}

case "${1:-}" in
  status) cmd_status ;;
  pull)   cmd_pull ;;
  push)   cmd_push ;;
  # 手动生成各工作区 AGENTS.md 记忆块(跨厂商桥接;可加 --dry-run/--only <name>)
  agents) "$PY" "$SCRIPT_DIR/render-agents.py" "${@:2}" ;;
  # 调试 SessionStart 记忆提示:模拟 hook 输入,打印会注入的 additionalContext
  context) echo '{}' | "$PY" "$SCRIPT_DIR/session-context.py" ;;
  # 采集标记为 vault:candidate 的记忆(晋升到个人知识库的第一步;可加 --out/--orphans/--workspace)
  promote) "$PY" "$SCRIPT_DIR/vault_candidates.py" "${@:2}" ;;
  # 未登记的 claude 工程目录补进 manifest(pull/push 会自动跑;可加 --dry-run 只看要补什么)
  autoregister) "$PY" "$SCRIPT_DIR/autoregister.py" "${@:2}" ;;
  *)      die "用法: sync.sh {pull|push|status|agents|context|promote|autoregister}" ;;
esac
