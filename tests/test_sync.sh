#!/usr/bin/env bash
# sync.sh 单元测试:临时 file:// 远端 + 机器A/B 两个克隆,不动真实数据
set -u
case "$OSTYPE" in
  msys|cygwin|win32)
    export PATH="/c/Program Files/Git/cmd:/c/Program Files/Git/usr/bin:/c/Program Files/Git/bin:/c/Windows:$PATH"
    ;;
esac
SYNC="$(cd "$(dirname "$0")/.." && pwd)/scripts/sync.sh"

# 转换为 python/JSON 可识别的本机路径:Windows Git Bash 下 /tmp/... 需转成 C:/...
# 注意用 pwd -W(长路径)而非 cygpath -m:后者会给 8.3 短名(ALAN~1.ZHA),
# 与 python os.getcwd() 的长路径对不上,导致 cwd 匹配类场景误判
native_path() {
  if command -v cygpath >/dev/null 2>&1; then
    (cd "$1" 2>/dev/null && pwd -W) 2>/dev/null || cygpath -m "$1"
  else
    printf '%s' "$1"
  fi
}

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
FAIL=0
ok()  { echo "  PASS: $1"; }
bad() { echo "  FAIL: $1"; FAIL=$((FAIL+1)); }

REMOTE="$TMP/remote"
PA="$TMP/projectsA"; PB="$TMP/projectsB"
MA="$TMP/machineA";  MB="$TMP/machineB"
SKILLS_A="$TMP/skillsA"; SKILLS_B="$TMP/skillsB"

# --- 搭建 ---
git init -b main -q "$REMOTE"
# 非 bare 远端须允许推送更新工作树,否则 push 默认被拒(refuse checked-out branch)
git -C "$REMOTE" config receive.denyCurrentBranch updateInstead
# 与真实仓库一致:.conflict-* 备份不入库(缺此行则测试仓库会把备份 commit 并随 merge 传播到对端,产生重复备份)
printf '*.conflict-*\n*.bak\n' > "$REMOTE/.gitignore"
(cd "$REMOTE" && git config user.name T && git config user.email t@t && echo "# mem" > README.md && git add . && git commit -qm init)
git clone -q "file://$REMOTE" "$MA" && (cd "$MA" && git config user.name A && git config user.email a@a)
git clone -q "file://$REMOTE" "$MB" && (cd "$MB" && git config user.name B && git config user.email b@b)
# 临时克隆里没有同步脚本:从当前 skill 的 scripts/ 复制一份进去
# (autoregister.py 也要补:sync.sh 每轮都会调它,缺了会静默走"失败不阻断"分支,集成路径测不到)
for f in repo_paths.py render-agents.py session-context.py sync_files.py autoregister.py manifest_io.py; do
  mkdir -p "$MA/scripts" "$MB/scripts"
  cp "$(dirname "$SYNC")/$f" "$MA/scripts/$f"
  cp "$(dirname "$SYNC")/$f" "$MB/scripts/$f"
done
mkdir -p "$PA" "$PB"
# B 本机也拥有 s-1 工作区(sync.sh pull 对"本机无此工作区"会跳过回填,故须预建目录)
mkdir -p "$PB/s-1/memory"

cat > "$MA/manifest.json" <<'EOF'
{
  "workspaces": [
    { "name": "proj1", "slug": "s-1", "localPath": "D:/work/proj1" }
  ]
}
EOF
cp "$MA/manifest.json" "$MB/manifest.json"

# --- 场景1: 首次 push ---
echo "== 场景1: 首次 push =="
mkdir -p "$PA/s-1/memory"
echo "memory-a" > "$PA/s-1/memory/first.md"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
[ -f "$REMOTE/memory/proj1/first.md" ] && ok "远端已收到 first.md" || bad "远端未收到 first.md"

# --- 场景2: 无变更不产生空 commit ---
echo "== 场景2: 无变更 =="
before="$(git -C "$REMOTE" log --oneline | wc -l)"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
after="$(git -C "$REMOTE" log --oneline | wc -l)"
[ "$before" = "$after" ] && ok "无空 commit" || bad "产生了空 commit ($before -> $after)"

# --- 场景3: 增量 push ---
echo "== 场景3: 增量 push =="
echo "memory-b" > "$PA/s-1/memory/second.md"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
[ -f "$REMOTE/memory/proj1/second.md" ] && ok "远端已收到 second.md" || bad "远端未收到 second.md"

# --- 场景4: 机器B pull 回填 ---
echo "== 场景4: B pull 回填 =="
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
[ -f "$PB/s-1/memory/first.md" ] && [ -f "$PB/s-1/memory/second.md" ] \
  && ok "B 已回填 first.md + second.md" || bad "B 回填不完整"

# --- 场景5: 真实冲突(两机改同一文件)---
# A push "memory-aaa";B 改本地为 "memory-bbb" 后 pull:
#   pull 先 flush push(B 版推到远端,预合并冲突)→ keep A 版 + 备份 B 副本 → 回填覆盖本地,本地 B 版备份
echo "== 场景5: 两机改同一文件,数据不丢 =="
echo "memory-aaa" > "$PA/s-1/memory/first.md"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
echo "memory-bbb" > "$PB/s-1/memory/first.md"
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
grep -q "memory-aaa" "$PB/s-1/memory/first.md" && ok "B 的 first.md 已回填为远端版" || bad "B 未回填远端版"
conflicts="$(ls "$PB/s-1/memory"/first.md.conflict-* 2>/dev/null | wc -l)"
[ "$conflicts" -ge 1 ] && ok "B 本地冲突备份存在 ($conflicts 个)" || bad "B 无冲突备份(本地 bbb 版本可能丢失)"
grep -q "memory-bbb" "$PB/s-1/memory"/first.md.conflict-* 2>/dev/null && ok "备份内容为 B 的 bbb 版本" || bad "备份内容非 B 版本"
# A 侧同样 pull 验证远端已含 B 的改动
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" pull >/dev/null 2>&1
grep -q "memory-aaa" "$PA/s-1/memory/first.md" && ok "A 拉取后保持 aaa 版本" || bad "A 版本异常"

# --- 场景6: manifest 含本机不存在的 slug → 跳过不报错 ---
echo "== 场景6: 本机缺失 slug =="
cat > "$MB/manifest.json" <<'EOF'
{
  "workspaces": [
    { "name": "proj1", "slug": "s-1", "localPath": "D:/work/proj1" },
    { "name": "ghost", "slug": "no-such-slug", "localPath": "D:/work/ghost" }
  ]
}
EOF
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
[ "$?" = "0" ] && ok "缺失 slug 不报错" || bad "缺失 slug 报错"

# --- 场景7: 数组格式 manifest(slugs 多 slug)→ 同 name 多 slug 都被处理 ---
echo "== 场景7: slugs 数组格式 =="
# proj1 用数组格式,关联两个 slug:s-1(已有记忆)和 s-3(新)
mkdir -p "$PB/s-3/memory"
echo "from-s3" > "$PB/s-3/memory/third.md"
cat > "$MB/manifest.json" <<'EOF'
{
  "workspaces": [
    { "name": "proj1", "slugs": ["s-1", "s-3"], "localPaths": ["D:/p1", "D:/p3"] }
  ]
}
EOF
# push:两个 slug 的记忆都应进 memory/proj1/
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" push >/dev/null 2>&1
[ -f "$REMOTE/memory/proj1/third.md" ] && ok "数组格式 slugs 的第二个 slug 记忆已 push" || bad "数组格式 slugs 未展开第二个 slug"
# pull 回填:s-1 的记忆应回填到 s-3 所在机器(同 name 不同 slug 共享仓库目录)
rm -f "$PB/s-1/memory/cross.md"
echo "cross" > "$PA/s-1/memory/cross.md"
# 先把 A 的 cross.md 推到远端
cat > "$MA/manifest.json" <<'EOF'
{ "workspaces": [ { "name": "proj1", "slug": "s-1", "localPath": "D:/p1" } ] }
EOF
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
# B 用数组格式 pull,验证 cross.md 能回填到 s-1
cat > "$MB/manifest.json" <<'EOF'
{
  "workspaces": [
    { "name": "proj1", "slugs": ["s-1", "s-3"], "localPaths": ["D:/p1", "D:/p3"] }
  ]
}
EOF
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
[ -f "$PB/s-1/memory/cross.md" ] && ok "数组格式 pull 回填正常" || bad "数组格式 pull 回填失败"
[ -f "$PB/s-3/memory/cross.md" ] && ok "数组格式 slugs 第二个 slug 也回填" || bad "数组格式 slugs 第二个 slug 未回填"

# --- skills 同步:准备(manifest 两机都有) ---
mkdir -p "$MA/skills" "$MB/skills" "$SKILLS_A" "$SKILLS_B"
cat > "$MA/skills/manifest.txt" <<'EOF'
# demo
demo-skill
EOF
cp "$MA/skills/manifest.txt" "$MB/skills/manifest.txt"

# --- 场景8: skills push(含子目录) ---
echo "== 场景8: skills push =="
mkdir -p "$SKILLS_A/demo-skill/refs"
cat > "$SKILLS_A/demo-skill/SKILL.md" <<'EOF'
---
name: demo-skill
description: demo skill for test
---
demo content
EOF
echo "ref-a" > "$SKILLS_A/demo-skill/refs/note.md"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" LOCAL_SKILLS_DIR="$SKILLS_A" "$SYNC" push >/dev/null 2>&1
[ -f "$REMOTE/skills/demo-skill/SKILL.md" ] && [ -f "$REMOTE/skills/demo-skill/refs/note.md" ] \
  && ok "远端已收到 skill(SKILL.md + 子目录 refs/note.md)" || bad "远端未收到 skill"

# --- 场景9: 未安装机器 pull 自动安装 ---
echo "== 场景9: B pull 自动安装 =="
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" LOCAL_SKILLS_DIR="$SKILLS_B" "$SYNC" pull >/dev/null 2>&1
[ -f "$SKILLS_B/demo-skill/SKILL.md" ] && [ -f "$SKILLS_B/demo-skill/refs/note.md" ] \
  && ok "B 自动安装 skill(含子目录)" || bad "B 未安装 skill"

# --- 场景10: skills 冲突,本地版本备份 ---
echo "== 场景10: skills 冲突备份 =="
echo "remote-v1" > "$REMOTE/skills/demo-skill/SKILL.md"
git -C "$REMOTE" add . && git -C "$REMOTE" commit -qm "skill v1"
echo "local-v1" > "$SKILLS_B/demo-skill/SKILL.md"
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" LOCAL_SKILLS_DIR="$SKILLS_B" "$SYNC" pull >/dev/null 2>&1
grep -q "remote-v1" "$SKILLS_B/demo-skill/SKILL.md" && ok "B 的 SKILL.md 已回填为远端版" || bad "B 未回填远端版"
conflicts="$(ls "$SKILLS_B/demo-skill"/SKILL.md.conflict-* 2>/dev/null | wc -l)"
[ "$conflicts" -ge 1 ] && ok "skill 冲突备份存在" || bad "skill 无冲突备份"
grep -q "local-v1" "$SKILLS_B/demo-skill"/SKILL.md.conflict-* 2>/dev/null && ok "备份内容为本地版本" || bad "备份内容非本地版本"

# --- 场景11: push 预合并冲突 → 中止,不覆盖远端(Task 6 review Important: 修复 push 侧静默覆盖) ---
# 真实事故重演(本机 hook push 覆盖另一台机器版本):
#   A push aaa;B 拉取后改同一文件为 bbb 并 push(远端=bbb)
#   A 本地(~/.claude)改同一文件为 ccc(未 push);且 A 仓库有上一轮 push 失败残留的本地 commit(与远端分叉)
#   A 跑 push → 预合并与远端冲突 → 必须 die 中止:退出非零、远端保持 bbb、复制步骤不得执行(工作树无 ccc)
# 注:若无残留本地 commit,预合并是干净的 fast-forward(merge base 即 A 自身 commit),不会触发冲突;
#   残留本地 commit(真实事故中由"已 commit 但 push 未上远端"产生)是与远端分叉、触发冲突的必要条件。
echo "== 场景11: push 合并冲突中止,不覆盖远端 =="
# 场景7 把 B 的 manifest 换成了双 slug 数组格式;同一 name 双 slug 共享仓库目录,
# push 复制时后一个 slug 的旧版本会覆盖前一个的新版本,故场景11 把 B 恢复为单 slug
cat > "$MB/manifest.json" <<'EOF'
{ "workspaces": [ { "name": "proj1", "slug": "s-1", "localPath": "D:/p1" } ] }
EOF
echo "aaa" > "$PA/s-1/memory/conflict-test.md"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
[ -f "$REMOTE/memory/proj1/conflict-test.md" ] && ok "A 已 push conflict-test.md(aaa)" || bad "A 未 push conflict-test.md"
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
echo "bbb" > "$PB/s-1/memory/conflict-test.md"
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" push >/dev/null 2>&1
grep -q "bbb" "$REMOTE/memory/proj1/conflict-test.md" && ok "B 已 push 同文件 bbb,远端现为 bbb" || bad "B 未 push bbb"
# A 本地(~/.claude)改同一文件为 ccc(未 push,模拟本地新版本)
echo "ccc" > "$PA/s-1/memory/conflict-test.md"
# 模拟真实事故残留:A 上一轮 sync 已把本地版本 commit 进仓库但 push 未上远端(本地 commit 与远端分叉)
echo "aaa-old" > "$MA/memory/proj1/conflict-test.md"
git -C "$MA" add memory/proj1/conflict-test.md
git -C "$MA" commit -qm "残留本地 commit(push 失败未上远端)"
# A 跑 push → 预合并与远端冲突 → 必须 die 中止
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
[ "$?" != "0" ] && ok "A push 因合并冲突中止(非零退出)" || bad "A push 未中止"
grep -q "bbb" "$REMOTE/memory/proj1/conflict-test.md" && ok "远端仍为 bbb,未被 ccc 覆盖" || bad "远端被 ccc 覆盖"
if grep -q "ccc" "$MA/memory/proj1/conflict-test.md" 2>/dev/null; then
  bad "A 仓库工作树残留 ccc(复制步骤在冲突后仍执行)"
else
  ok "A 仓库工作树无 ccc 残留"
fi

# --- 场景12: push clean-merge 覆盖远端新版 → 备份远端版本(Task 6 re-review Open Important 真实事故路径) ---
# 场景11 只封死了 merge 失败分支;真实事故走的是 clean-merge:merge 成功(工作树更新为远端新版),
# 随后复制步骤用本机旧版静默覆盖远端新版。与 pull 侧 .conflict 备份对等,push 侧同样备份:
#   A push X=aaa → 远端 aaa;B pull 后改 X=bbb 并 push → 远端 bbb;
#   A 本地 ~/.claude 的 X 仍是 aaa(旧版,未动);A 仓库 HEAD 未改 X(无残留 commit),
#   故 A push 时预合并干净成功(fast-forward),复制将用旧版 aaa 覆盖远端新版 bbb。
#   期望:exit 0;远端 X=aaa(last-write-wins 语义保留);A 仓库出现 X.conflict-* 备份且内容为 bbb(远端版本被保留)。
#   无噪音:A 新增文件 Y(远端没有)→ push → Y 不产生任何 .conflict 备份。
echo "== 场景12: 仓库侧更新不被本地旧副本覆盖 =="
# 场景11 留下 A 仓库与远端分叉的残留 commit(改了同一文件),先对齐远端,确保本次预合并干净成功
git -C "$MA" fetch origin -q
git -C "$MA" reset --hard origin/main -q
echo "aaa" > "$PA/s-1/memory/clean-merge.md"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
grep -q "aaa" "$REMOTE/memory/proj1/clean-merge.md" && ok "A 已 push clean-merge.md(aaa)" || bad "A 未 push clean-merge.md"
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
echo "bbb" > "$PB/s-1/memory/clean-merge.md"
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" push >/dev/null 2>&1
grep -q "bbb" "$REMOTE/memory/proj1/clean-merge.md" && ok "B 已 push clean-merge.md=bbb,远端现为 bbb" || bad "B 未 push bbb"
# A 本地 ~/.claude 仍是 aaa 且**自上次同步以来没动过** → 仓库侧的 bbb 更新胜出,回填到 A 本地。
# (旧实现是反过来的:本地 aaa 无条件覆盖远端 bbb,把 bbb 降级成 .conflict-* 备份文件)
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
[ "$?" = "0" ] && ok "A push 成功(exit 0)" || bad "A push 退出非零"
grep -q "bbb" "$REMOTE/memory/proj1/clean-merge.md" && ok "远端仍为 bbb(更新的版本没被旧副本覆盖)" || bad "远端被本地旧副本 aaa 覆盖了"
grep -q "bbb" "$PA/s-1/memory/clean-merge.md" && ok "A 本地已回填为 bbb" || bad "A 本地未回填远端版本"
backups="$(ls "$MA/memory/proj1"/clean-merge.md.conflict-* 2>/dev/null | wc -l)"
[ "$backups" = "0" ] && ok "无 .conflict 备份(本地侧无改动,没有东西可丢)" || bad "产生了多余的 .conflict 备份 ($backups 个)"
# 本地确实改过时,冲突要保留两边
echo "ccc" > "$PA/s-1/memory/clean-merge.md"
echo "ddd" > "$PB/s-1/memory/clean-merge.md"
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" push >/dev/null 2>&1
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
grep -q "ddd" "$REMOTE/memory/proj1/clean-merge.md" && ok "两侧都改时仓库版本胜出(ddd)" || bad "两侧都改但仓库版本未胜出"
# 被顶掉的是「本地侧」的版本,所以备份落在本地记忆目录(不是仓库目录)
grep -q "ccc" "$PA/s-1/memory"/clean-merge.md.conflict-* 2>/dev/null && ok "本地版本 ccc 已备份,未丢失" || bad "本地版本 ccc 丢失"
grep -q "ddd" "$PA/s-1/memory/clean-merge.md" && ok "本地已被对齐为仓库版本 ddd" || bad "本地未对齐为仓库版本"
# 无噪音断言:新增文件 Y(远端没有)→ push → 不产生任何 .conflict 备份
echo "y" > "$PA/s-1/memory/clean-new.md"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
[ -f "$REMOTE/memory/proj1/clean-new.md" ] && ok "新文件 clean-new.md 已 push" || bad "新文件 clean-new.md 未 push"
noise="$(ls "$MA/memory/proj1"/clean-new.md.conflict-* 2>/dev/null | wc -l)"
[ "$noise" = "0" ] && ok "clean-new.md 无 .conflict 备份(无噪音)" || bad "clean-new.md 产生了多余的 .conflict 备份"

# --- 场景13: 跨厂商桥接 — pull 生成/更新工作区 AGENTS.md 标记块 ---
# 用户已有的 AGENTS.md 内容必须保留;块内为记忆索引;重复 pull 不重复追加
echo "== 场景13: AGENTS.md 跨厂商桥接 =="
WS="$TMP/ws-a"; mkdir -p "$WS"
printf '# My Rules\n\nkeep me\n' > "$WS/AGENTS.md"
cat > "$MB/manifest.json" <<EOF
{ "workspaces": [ { "name": "proj1", "slug": "s-1", "localPath": "$(native_path "$WS")" } ] }
EOF
# MEMORY.md 走正常链路进入 B 的仓库副本(A push → B pull 的 reset 会覆盖未提交文件,故不能直接写工作树)
printf -- "- [第一条](x.md) - hook\n" > "$PA/s-1/memory/MEMORY.md"
AGENT_MEMORY_DIR="$MA" MANIFEST_PATH="$MA/manifest.json" CLAUDE_PROJECTS_DIR="$PA" "$SYNC" push >/dev/null 2>&1
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
grep -q "agent-memory:begin" "$WS/AGENTS.md" && ok "pull 生成 AGENTS.md 标记块" || bad "AGENTS.md 未生成"
grep -q "MEMORY.md" "$WS/AGENTS.md" && ok "AGENTS.md 含记忆索引路径" || bad "AGENTS.md 缺索引路径"
grep -q "第一条" "$WS/AGENTS.md" && ok "AGENTS.md 内联了记忆索引内容" || bad "AGENTS.md 未内联索引"
grep -q "keep me" "$WS/AGENTS.md" && ok "块外用户内容保留" || bad "用户内容被覆盖"
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
n="$(grep -c "agent-memory:begin" "$WS/AGENTS.md")"
[ "$n" = "1" ] && ok "重复 pull 不重复追加(幂等)" || bad "AGENTS.md 出现 $n 个标记块"

# --- 场景14: agentsMd:false 关闭桥接 ---
echo "== 场景14: agentsMd:false =="
WS2="$TMP/ws-b"; mkdir -p "$WS2"
cat > "$MB/manifest.json" <<EOF
{ "workspaces": [ { "name": "proj1", "slug": "s-1", "localPath": "$(native_path "$WS2")", "agentsMd": false } ] }
EOF
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
[ ! -f "$WS2/AGENTS.md" ] && ok "agentsMd:false 不生成 AGENTS.md" || bad "agentsMd:false 仍生成了 AGENTS.md"

# --- 场景15: agent CLI 无关 — 本机无工作区目录时不报错 ---
echo "== 场景15: localPath 不存在 =="
cat > "$MB/manifest.json" <<EOF
{ "workspaces": [ { "name": "proj1", "slug": "s-1", "localPath": "$(native_path "$TMP")/no-such-ws" } ] }
EOF
AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" CLAUDE_PROJECTS_DIR="$PB" "$SYNC" pull >/dev/null 2>&1
[ "$?" = "0" ] && ok "localPath 不存在时 pull 正常退出" || bad "localPath 不存在导致 pull 失败"

# --- 场景16: SessionStart 记忆提醒(经 sync.sh context,按 cwd 匹配工作区) ---
echo "== 场景16: SessionStart 记忆提醒 =="
cat > "$MB/manifest.json" <<EOF
{ "workspaces": [ { "name": "proj1", "slug": "s-1", "localPath": "$(native_path "$WS")" } ] }
EOF
out="$(cd "$WS" && AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" bash "$SYNC" context)"
case "$out" in *additionalContext*) ok "注入 additionalContext(hook JSON)" ;; *) bad "未注入 additionalContext: $out" ;; esac
case "$out" in *"MEMORY.md"*) ok "提醒含记忆索引路径" ;; *) bad "提醒缺索引路径" ;; esac
# 非工作区目录:应静默无输出
out="$(cd "$TMP" && AGENT_MEMORY_DIR="$MB" MANIFEST_PATH="$MB/manifest.json" bash "$SYNC" context)"
[ -z "$out" ] && ok "非工作区静默(无输出)" || bad "非工作区仍输出: $out"

# --- 汇总 ---
echo "=============================="
if [ "$FAIL" = "0" ]; then echo "ALL TESTS PASSED"; exit 0; else echo "$FAIL TESTS FAILED"; exit 1; fi
