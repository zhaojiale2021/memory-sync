#!/usr/bin/env bash
# 扫描 ~/.claude/projects/*/memory/ 生成 manifest.json 初稿
set -u
# Windows(msys/cygwin)需挂 Git-for-Windows PATH;Linux/macOS 跳过
case "$OSTYPE" in
  msys|cygwin|win32)
    GITBIN="/c/Program Files/Git"
    export PATH="$GITBIN/cmd:$GITBIN/usr/bin:$GITBIN/bin:/c/Windows:$PATH"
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
CLAUDE_PROJECTS="${CLAUDE_PROJECTS_DIR:-$HOME/.claude/projects}"
OUT="${MANIFEST_PATH:-$REPO_DIR/manifest.json}"

entries=""
count=0
for memdir in "$CLAUDE_PROJECTS"/*/memory; do
  [ -d "$memdir" ] || continue
  slug="$(basename "$(dirname "$memdir")")"
  # 从会话 jsonl 的 cwd 字段反推真实路径:jsonl 第一行可能是 last-prompt/mode,
  # 无 cwd;故按新→旧遍历所有 jsonl,取第一个含 cwd 字段的文件的首次出现
  cwd=""
  for latest in $(ls -t "$(dirname "$memdir")"/*.jsonl 2>/dev/null); do
    cwd="$(grep -m1 -o '"cwd":"[^"]*"' "$latest" | sed -E 's/.*"cwd":"([^"]*)"/\1/' | sed -n '1p')"
    [ -n "$cwd" ] && break
  done
  if [ -n "$cwd" ]; then
    # jsonl 中反斜杠双重转义:统一转正斜杠;合并重复斜杠但保留 UNC 前导 //
    cwd="$(printf '%s' "$cwd" | sed -e 's/\\/\//g' -e 's:\([^/]\)/\{2,\}:\1/:g' -e 's:^///*://:g')"
  else
    cwd="$slug"
  fi
  base="$(basename -- "$cwd")"
  [ -z "$base" ] && base="$slug"
  count=$((count+1))
  entries="$entries
  {
    \"name\": \"$base\",
    \"slugs\": [\"$slug\"],
    \"localPaths\": [\"$cwd\"]
  },"
done

entries="$(printf '%s' "$entries" | sed '$s/,$//')"
{
  printf '{\n  "workspaces": [\n'
  printf '%s\n' "$entries"
  printf '  ]\n}\n'
} > "$OUT"
echo "生成 $OUT,共 $count 个工作区"
echo "下一步:人工核对 name 可读唯一、localPath 准确,必要时编辑后重跑或直接改文件"
