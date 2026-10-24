#!/usr/bin/env bash
# scripts/v2/frontend_sync.sh 的测试：全部在临时目录里做，不碰真实的仓库和运行副本。
# 用法（WSL）：bash frontend/scripts/test_frontend_sync.sh      任何一项失败 → 退出码 1
#   在别处运行时用 SYNC=/path/to/scripts/v2/frontend_sync.sh 指定被测脚本。
set -uo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SYNC=${SYNC:-$(cd "$here/../.." && pwd)/scripts/v2/frontend_sync.sh}
[ -f "$SYNC" ] || { echo "找不到同步脚本：$SYNC"; exit 1; }

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
export QM_SYNC_REPO_DIR="$T/repo/frontend"
export QM_SYNC_LOCK_DIR="$T/locks"   # 锁文件也放进临时目录
W="$T/win/frontend_run"
mkdir -p "$T/repo/frontend/src/components" "$T/repo/frontend/scripts" "$QM_SYNC_LOCK_DIR"

pass=0; fail=0
ok() { echo "  PASS  $1"; pass=$((pass + 1)); }
ng() { echo "  FAIL  $1${2:+  — $2}"; fail=$((fail + 1)); }
check() { if eval "$2"; then ok "$1"; else ng "$1" "$3"; fi; }
sha() { sha256sum "$1" | cut -d' ' -f1; }
run() { out=$(bash "$SYNC" "$@" 2>&1); rc=$?; }

R="$QM_SYNC_REPO_DIR"
printf 'export const A = 1;\n' > "$R/src/a.ts"
printf 'console.log("b");\n' > "$R/src/components/b.tsx"
printf '{"name":"x"}\n' > "$R/package.json"
printf '中文内容\n' > "$R/src/components/中文 文件.tsx"
mkdir -p "$R/node_modules/pkg" "$R/dist" "$R/.claude"
printf 'nm\n' > "$R/node_modules/pkg/index.js"
printf 'built\n' > "$R/dist/index.html"
printf 'cfg\n' > "$R/.claude/settings.json"
printf '{}\n' > "$R/tsconfig.tsbuildinfo"

echo "== 1. push 到空目录"
run push "$W"
check "1a push 成功" '[ $rc -eq 0 ]' "rc=$rc $out"
check "1b 源文件都复制过去（含空格和中文文件名）" '[ -f "$W/src/a.ts" ] && [ -f "$W/src/components/b.tsx" ] && [ -f "$W/src/components/中文 文件.tsx" ] && [ -f "$W/package.json" ]'
check "1c node_modules / dist / .claude / tsconfig.tsbuildinfo 不复制" '[ ! -e "$W/node_modules" ] && [ ! -e "$W/dist" ] && [ ! -e "$W/.claude" ] && [ ! -e "$W/tsconfig.tsbuildinfo" ]'
check "1d 清单存在，记录 4 个文件且 sha256 正确" 'python3 -c "import json,sys; m=json.load(open(sys.argv[1])); f=m[\"files\"]; assert len(f)==4, f; assert f[\"src/a.ts\"]==sys.argv[2]; assert m[\"direction\"]==\"push\"" "$W/.qm_sync_manifest.json" "$(sha "$R/src/a.ts")"'

echo "== 2. 运行副本里改文件 → pull 进仓库"
mkdir -p "$W/node_modules/winpkg" "$W/dist"
printf 'win nm\n' > "$W/node_modules/winpkg/index.js"
printf 'win dist\n' > "$W/dist/app.js"
printf '{}\n' > "$W/tsconfig.tsbuildinfo"
printf 'export const A = 2;\n' > "$W/src/a.ts"
printf 'export const C = 3;\n' > "$W/src/c.ts"
run pull "$W"
check "2a pull 成功" '[ $rc -eq 0 ]' "rc=$rc $out"
check "2b 改动和新增文件进了仓库" 'grep -q "A = 2" "$R/src/a.ts" && [ -f "$R/src/c.ts" ]'
check "2c 运行副本的 node_modules / dist / tsbuildinfo 不进仓库，仓库自己的也不被删" '[ ! -e "$R/node_modules/winpkg" ] && [ ! -e "$R/dist/app.js" ] && [ -f "$R/node_modules/pkg/index.js" ] && [ -f "$R/dist/index.html" ] && [ -f "$R/.claude/settings.json" ]'
check "2d 清单更新为 pull、5 个文件" 'python3 -c "import json,sys; m=json.load(open(sys.argv[1])); assert m[\"direction\"]==\"pull\" and m[\"n_files\"]==5" "$W/.qm_sync_manifest.json"'

echo "== 3. 两边都改了同一个文件 → pull 拒绝"
printf 'export const A = "repo";\n' > "$R/src/a.ts"
printf 'export const A = "win";\n' > "$W/src/a.ts"
before=$(sha "$R/src/a.ts")
run pull "$W"
check "3a 退出码 3（拒绝）" '[ $rc -eq 3 ]' "rc=$rc"
check "3b 打印出冲突文件" 'echo "$out" | grep -q "冲突 src/a.ts"' "$out"
check "3c 仓库文件没有被改" '[ "$(sha "$R/src/a.ts")" = "$before" ]'
run status "$W"
check "3d status 列出两边的改动和冲突" 'echo "$out" | grep -q "冲突 src/a.ts"' "$out"
run pull "$W" --dry-run
check "3e --dry-run 也报告冲突" '[ $rc -eq 3 ]' "rc=$rc"

echo "== 4. --force 覆盖"
run pull "$W" --force
check "4a pull --force 成功并覆盖" '[ $rc -eq 0 ] && grep -q "win" "$R/src/a.ts"' "rc=$rc $out"

echo "== 5. 仓库里新加、从没同步过的文件 → pull 会删它 → 拒绝"
printf 'new in repo\n' > "$R/src/only_repo.ts"
run pull "$W"
check "5a 拒绝删除未同步的新文件" '[ $rc -eq 3 ] && [ -f "$R/src/only_repo.ts" ] && echo "$out" | grep -q "冲突 src/only_repo.ts"' "rc=$rc $out"
run push "$W"
check "5b 改成 push 把它带到运行副本（运行副本那边没改过）" '[ $rc -eq 0 ] && [ -f "$W/src/only_repo.ts" ]' "rc=$rc $out"

echo "== 6. 运行副本里删掉一个已同步的文件 → pull 同步删除"
rm "$W/src/c.ts"
run pull "$W"
check "6a pull 成功，仓库里的 c.ts 被删除" '[ $rc -eq 0 ] && [ ! -e "$R/src/c.ts" ]' "rc=$rc $out"

echo "== 7. push 方向：运行副本改过 → 拒绝；--force 覆盖"
printf 'edited on windows\n' > "$W/src/components/b.tsx"
printf 'edited in repo\n' > "$R/src/components/b.tsx"
run push "$W"
check "7a push 拒绝覆盖运行副本里改过的文件" '[ $rc -eq 3 ] && grep -q "windows" "$W/src/components/b.tsx" && echo "$out" | grep -q "冲突 src/components/b.tsx"' "rc=$rc $out"
run push "$W" --force
check "7b push --force 覆盖" '[ $rc -eq 0 ] && grep -q "repo" "$W/src/components/b.tsx"' "rc=$rc"
check "7c push 不删运行副本的 node_modules / dist / 清单" '[ -f "$W/node_modules/winpkg/index.js" ] && [ -f "$W/dist/app.js" ] && [ -f "$W/.qm_sync_manifest.json" ]'

echo "== 8. 只有源端改了 → 不算冲突"
printf 'export const A = "win2";\n' > "$W/src/a.ts"
run pull "$W"
check "8a 正常 pull" '[ $rc -eq 0 ] && grep -q "win2" "$R/src/a.ts"' "rc=$rc $out"
printf 'same\n' > "$W/src/same.ts"; printf 'same\n' > "$R/src/same.ts"
run pull "$W"
check "8b 两边新增了内容相同的文件 → 不需要覆盖，不算冲突" '[ $rc -eq 0 ]' "rc=$rc $out"

echo "== 9. 没有清单时：目标端有不同内容 → 拒绝；目标为空 → 可以"
W2="$T/win/second"
mkdir -p "$W2/src"; printf 'other\n' > "$W2/src/a.ts"
run push "$W2"
check "9a 没有清单、目标端已有不同文件 → 拒绝" '[ $rc -eq 3 ] && grep -q other "$W2/src/a.ts"' "rc=$rc"
run push "$T/win/third"
check "9b 没有清单、目标为空 → 成功" '[ $rc -eq 0 ] && [ -f "$T/win/third/src/a.ts" ]' "rc=$rc"

echo "== 10. --dry-run 不改任何东西"
printf 'dry\n' > "$W/src/dry.ts"
run pull "$W" --dry-run
check "10a dry-run 成功但仓库里没有 dry.ts" '[ $rc -eq 0 ] && [ ! -e "$R/src/dry.ts" ] && echo "$out" | grep -q "新增 src/dry.ts"' "rc=$rc $out"

echo "== 11. 换了仓库目录 → 拒绝（清单不可比）"
mkdir -p "$T/other_repo/frontend/src"
cp "$R/src/a.ts" "$T/other_repo/frontend/src/a.ts"
out=$(QM_SYNC_REPO_DIR="$T/other_repo/frontend" bash "$SYNC" pull "$W" 2>&1); rc=$?
check "11a 清单的 repo_dir 和这次不同 → 退出码 3" '[ $rc -eq 3 ] && echo "$out" | grep -q "换了仓库目录"' "rc=$rc $out"

echo "== 12. 参数校验与 Windows 路径"
run bogus "$W"
check "12a 未知命令 → 退出码 2" '[ $rc -eq 2 ]' "rc=$rc"
run pull "$W" --oops
check "12b 未知参数 → 退出码 2" '[ $rc -eq 2 ]' "rc=$rc"
if command -v wslpath >/dev/null; then
  run status 'C:\definitely_not_here_qm'
  check "12c D:\\… 形式的路径经 wslpath 转成 /mnt/…（不存在时报错退出 2）" '[ $rc -eq 2 ] && echo "$out" | grep -q "/mnt/c/definitely_not_here_qm"' "rc=$rc $out"
fi

echo "== 13. 目标端上次同步后删掉的文件：同步会把它恢复 → 也算冲突"
run pull "$W"
check "13a 先同步一次（把 10 里的 dry.ts 带进仓库）" '[ $rc -eq 0 ] && [ -f "$R/src/dry.ts" ]' "rc=$rc $out"
rm "$R/src/dry.ts"
run pull "$W"
check "13b 仓库里删掉、运行副本没动 → pull 拒绝恢复它" '[ $rc -eq 3 ] && [ ! -e "$R/src/dry.ts" ] && echo "$out" | grep -q "冲突 src/dry.ts（目标端上次同步后删掉了它"' "rc=$rc $out"
printf 'dry2\n' > "$W/src/dry.ts"
run pull "$W"
check "13c 仓库里删掉、运行副本又改了 → 仍然拒绝" '[ $rc -eq 3 ] && [ ! -e "$R/src/dry.ts" ]' "rc=$rc"
run pull "$W" --force
check "13d --force 照样恢复（内容是运行副本的新版本）" '[ $rc -eq 0 ] && grep -q dry2 "$R/src/dry.ts"' "rc=$rc $out"

echo "== 14. 权限：新建的文件 644、目录 755（Windows 盘上显示为 777），已有文件保持原权限"
printf '#!/bin/sh\necho v1\n' > "$R/scripts/run.sh"; chmod 755 "$R/scripts/run.sh"
run push "$W"
check "14a push 成功" '[ $rc -eq 0 ]' "rc=$rc $out"
printf '#!/bin/sh\necho v2\n' > "$W/scripts/run.sh"
mkdir -p "$W/src/newdir"; printf 'n\n' > "$W/src/newdir/x.ts"; printf 'p\n' > "$W/src/newperm.ts"
chmod 777 "$W/src/newdir" "$W/src/newdir/x.ts" "$W/src/newperm.ts" "$W/scripts/run.sh"
run pull "$W"
check "14b 新文件进仓库是 644、新目录 755" '[ $rc -eq 0 ] && [ "$(stat -c %a "$R/src/newperm.ts")" = 644 ] && [ "$(stat -c %a "$R/src/newdir/x.ts")" = 644 ] && [ "$(stat -c %a "$R/src/newdir")" = 755 ]' "rc=$rc $(stat -c '%a %n' "$R/src/newperm.ts" "$R/src/newdir" "$R/src/newdir/x.ts" 2>&1)"
check "14c 已有的可执行脚本内容更新、仍然是 755" 'grep -q v2 "$R/scripts/run.sh" && [ "$(stat -c %a "$R/scripts/run.sh")" = 755 ]' "$(stat -c '%a' "$R/scripts/run.sh")"

echo "== 15. 同一个运行副本同时只能有一个同步"
key=$(printf '%s' "$(realpath -m "$W")" | sha256sum | cut -c1-16)
lf="$QM_SYNC_LOCK_DIR/qm_frontend_sync_${key}.lock"
( flock 8; sleep 3 ) 8>"$lf" &
holder=$!
sleep 0.5
printf 'during lock\n' > "$W/src/locked.ts"
run pull "$W"
check "15a 另一个进程持有锁 → 退出码 5，什么都不改" '[ $rc -eq 5 ] && [ ! -e "$R/src/locked.ts" ] && echo "$out" | grep -q "另一个同步正在进行"' "rc=$rc $out"
wait "$holder"
run pull "$W"
check "15b 锁释放后正常同步" '[ $rc -eq 0 ] && [ -f "$R/src/locked.ts" ]' "rc=$rc $out"

echo "== 16. 清单损坏 → 按“没有基线”处理：会覆盖的文件都算冲突"
cp "$W/.qm_sync_manifest.json" "$T/manifest.bak"
printf '{broken' > "$W/.qm_sync_manifest.json"
printf 'export const A = "after-broken";\n' > "$W/src/a.ts"
before=$(sha "$R/src/a.ts")
run pull "$W"
check "16a 拒绝（退出码 3），说明清单读不出来，仓库文件没变" '[ $rc -eq 3 ] && echo "$out" | grep -q "清单读不出来" && [ "$(sha "$R/src/a.ts")" = "$before" ]' "rc=$rc $out"
run status "$W"
check "16b status 也说明清单不可用" '[ $rc -eq 0 ] && echo "$out" | grep -q "没有可用的清单"' "rc=$rc $out"
run pull "$W" --force
check "16c --force 同步并重写出有效清单" '[ $rc -eq 0 ] && grep -q after-broken "$R/src/a.ts" && python3 -c "import json,sys; m=json.load(open(sys.argv[1])); assert m[\"direction\"]==\"pull\" and len(m[\"files\"])==m[\"n_files\"]" "$W/.qm_sync_manifest.json"' "rc=$rc $out"

echo "== 17. 写清单时留下的临时文件不参与同步"
printf 'junk\n' > "$W/.qm_sync_manifest.abc123.tmp"
run pull "$W"
check "17a pull 成功、临时文件没有进仓库" '[ $rc -eq 0 ] && [ ! -e "$R/.qm_sync_manifest.abc123.tmp" ] && ! echo "$out" | grep -q "abc123"' "rc=$rc $out"

echo
echo "$pass/$((pass + fail)) passed"
[ $fail -eq 0 ]
