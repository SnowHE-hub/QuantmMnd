#!/usr/bin/env bash
# scripts/v2/frontend_sync.sh — 仓库 frontend/ 与 Windows 运行副本之间的同步（在 WSL 里运行，用 rsync 复制）。
#
# 为什么需要它：Node / npm 只装在 Windows 上，前端要在 Windows 的运行副本里构建和测试；源码以仓库 frontend/ 为准。
#
# 用法：
#   frontend_sync.sh pull   <windows_dir> [--force] [--dry-run]   Windows 运行副本 → 仓库 frontend/
#   frontend_sync.sh push   <windows_dir> [--force] [--dry-run]   仓库 frontend/ → Windows 运行副本
#   frontend_sync.sh status <windows_dir>                         两边相对上次同步各改了什么（只读）
#   <windows_dir> 写 /mnt/d/... 或 D:\...（后者用 wslpath 转换）。
#
# 规则：
#   - 两个方向都排除 node_modules/、dist/、.claude/、tsconfig.tsbuildinfo 和清单文件本身（含写清单时的临时文件）；
#     目标端被排除的文件不会被删除（rsync --delete 不碰被排除的路径）。
#   - 清单 <windows_dir>/.qm_sync_manifest.json 记录上次同步完成时每个文件的 sha256（那一刻两边完全相同）。
#   - 同步会让目标端变成源端的样子：覆盖、新建或删除一些文件。只要其中某个文件在目标端自上次同步以来有过改动
#     （内容改了、上次同步后新加的、或者上次同步后删掉的——同步会把删掉的文件恢复），就判为冲突：
#     拒绝整次同步、列出这些文件、什么都不改；加 --force 才照样执行。
#     没有清单（第一次同步）或清单损坏时，目标端任何会被覆盖或删除的文件都算冲突。
#   - 同一个运行副本同一时间只允许一个同步（flock）。
#   - 新建的文件权限为 644、目录 755（Windows 盘上的文件在 WSL 里显示为 777，不能把可执行位带进 git）；
#     已有文件保持原来的权限。
#   - 同步后逐个文件核对两边 sha256 一致，再写新清单。
#
# 退出码：0 成功；2 用法错误；3 有冲突、拒绝同步；4 同步后核对不一致（清单不更新）；5 另一个同步正在进行。
# 仓库目录默认是本脚本所在仓库的 frontend/；测试时可用环境变量 QM_SYNC_REPO_DIR 指定。
set -euo pipefail

MANIFEST_NAME=".qm_sync_manifest.json"
usage() {
  sed -n '4,10p' "$0" >&2
  exit 2
}

[ $# -ge 2 ] || usage
cmd=$1
win_arg=$2
shift 2
force=0
dry=0
for a in "$@"; do
  case "$a" in
    --force) force=1 ;;
    --dry-run) dry=1 ;;
    *) echo "未知参数：$a" >&2; usage ;;
  esac
done
case "$cmd" in pull|push|status) ;; *) usage ;; esac

if [[ "$win_arg" =~ ^[A-Za-z]:[\\/] ]]; then
  win_dir=$(wslpath -u "$win_arg")
else
  win_dir=$win_arg
fi
win_dir=${win_dir%/}

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo_dir=${QM_SYNC_REPO_DIR:-$(cd "$script_dir/../.." && pwd)/frontend}
repo_dir=${repo_dir%/}

[ -d "$repo_dir" ] || { echo "仓库前端目录不存在：$repo_dir" >&2; exit 2; }
if [ "$cmd" = "pull" ] || [ "$cmd" = "status" ]; then
  [ -d "$win_dir" ] || { echo "Windows 运行副本不存在：$win_dir" >&2; exit 2; }
fi
for c in rsync python3 flock sha256sum realpath; do
  command -v "$c" >/dev/null || { echo "需要 $c" >&2; exit 2; }
done

manifest="$win_dir/$MANIFEST_NAME"
if [ "$cmd" = "pull" ]; then src=$win_dir; dst=$repo_dir; else src=$repo_dir; dst=$win_dir; fi

# ---------------------------------------------------------------- 清单与冲突判定（python3，只用标准库）
helper() {
  python3 - "$@" <<'PY'
import hashlib, json, os, subprocess, sys, tempfile
from datetime import datetime, timezone

EXCL_DIRS = {"node_modules", "dist", ".claude"}
EXCL_FILES = {"tsconfig.tsbuildinfo"}
MANIFEST = ".qm_sync_manifest.json"

def tree(root):
    """root 下所有参与同步的普通文件 → sha256（不跟随符号链接；排除规则与 rsync 的 --exclude 一致）。"""
    out = {}
    if not os.path.isdir(root):
        return out
    for d, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(x for x in dirs if x not in EXCL_DIRS)
        for f in sorted(files):
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if f in EXCL_FILES or rel == MANIFEST or (rel.startswith(MANIFEST[:-4]) and rel.endswith(".tmp")) \
                    or os.path.islink(p) or not os.path.isfile(p):
                continue
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out[rel] = h.hexdigest()
    return out

def load(manifest):
    """返回 (清单, 问题说明)。清单不存在 → (None, None)；损坏 → (None, 说明)。"""
    if not os.path.exists(manifest):
        return None, None
    try:
        with open(manifest, encoding="utf-8") as fh:
            m = json.load(fh)
        if not isinstance(m, dict) or not isinstance(m.get("files"), dict):
            return None, "清单格式不对（没有 files）"
        return m, None
    except (OSError, ValueError) as e:
        return None, f"清单读不出来（{e}）"

mode = sys.argv[1]

if mode == "plan":
    _, _, src, dst, manifest, repo_dir, force = sys.argv
    S, D = tree(src), tree(dst)
    M, problem = load(manifest)
    if problem:
        print(f"{problem}：按“没有清单”处理（目标端任何会被覆盖或删除的文件都算冲突）。")
    base = M["files"] if M else None
    if M and os.path.realpath(M.get("repo_dir", "")) != os.path.realpath(repo_dir):
        print(f"清单记录的仓库目录是 {M.get('repo_dir')}，这次是 {repo_dir}。")
        if force != "1":
            print("拒绝同步（换了仓库目录，清单不可比）；确认无误后加 --force。")
            sys.exit(3)
    write = sorted(p for p in S if D.get(p) != S[p])      # 目标端要新建或覆盖的
    delete = sorted(p for p in D if p not in S)            # 目标端要删除的

    def dst_changed(p):
        """目标端这个路径自上次同步以来有没有改动（修改 / 新增 / 删除都算）。"""
        if base is None:
            return p in D                                  # 没有基线：目标端已有的文件都不能动
        return base.get(p) != D.get(p)

    def why(p):
        if base is None:
            return "没有同步基线"
        if p not in D:
            return "目标端上次同步后删掉了它，这次会恢复"
        if p not in base:
            return "目标端上次同步后新加的"
        return "目标端上次同步后改过"

    conflicts = [p for p in sorted(set(write) | set(delete)) if dst_changed(p)]
    print(f"源 {src}：{len(S)} 个文件；目标 {dst}：{len(D)} 个文件；清单：{'有（' + str(M.get('synced_at', '?')) + ' ' + str(M.get('direction', '?')) + '）' if M else '无'}")
    print(f"将新增 {sum(p not in D for p in write)} 个、覆盖 {sum(p in D for p in write)} 个、删除 {len(delete)} 个文件")
    for p in write:
        print(("  覆盖 " if p in D else "  新增 ") + p)
    for p in delete:
        print("  删除 " + p)
    if conflicts:
        print(f"目标端有 {len(conflicts)} 个文件自上次同步以来有改动，这次同步会覆盖、删除或恢复它们：")
        for p in conflicts:
            print(f"  冲突 {p}（{why(p)}）")
        if force != "1":
            print("拒绝同步，什么都没改。先把这些改动合到源端，或者确认可以丢弃后加 --force。")
            sys.exit(3)
        print("--force：照样执行。")
    sys.exit(0)

if mode == "record":
    _, _, src, dst, manifest, repo_dir, win_dir, direction = sys.argv
    S, D = tree(src), tree(dst)
    if S != D:
        diff = sorted(set(S) ^ set(D) | {p for p in S if p in D and S[p] != D[p]})
        print("同步后两边不一致（同步过程中有文件被改动？清单没有更新）：", *diff[:50], sep="\n  ")
        sys.exit(4)
    head = None
    try:
        head = subprocess.run(["git", "-C", repo_dir, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip() or None
    except Exception:
        head = None
    rec = {"version": 1, "synced_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
           "direction": direction, "repo_dir": repo_dir, "windows_dir": win_dir, "repo_git_head": head,
           "excluded": sorted(EXCL_DIRS) + sorted(EXCL_FILES) + [MANIFEST], "n_files": len(D), "files": D}
    fd, tmp = tempfile.mkstemp(dir=win_dir, prefix=".qm_sync_manifest.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, manifest)
    print(f"核对通过：{len(D)} 个文件两边 sha256 一致；清单已写入 {manifest}")
    sys.exit(0)

if mode == "status":
    _, _, repo_dir, win_dir, manifest = sys.argv
    R, W = tree(repo_dir), tree(win_dir)
    M, problem = load(manifest)
    if M is None:
        same = R == W
        print(f"{problem + '。' if problem else ''}没有可用的清单。仓库 {len(R)} 个文件，运行副本 {len(W)} 个文件，内容{'完全相同' if same else '不同'}。")
        for p in sorted(set(R) | set(W)):
            if R.get(p) != W.get(p):
                print(f"  不同 {p}（仓库{'有' if p in R else '无'}，运行副本{'有' if p in W else '无'}）")
        sys.exit(0)
    B = M["files"]
    def changes(X):
        return {p: ("新增" if p not in B else "删除" if p not in X else "修改") for p in set(B) | set(X) if B.get(p) != X.get(p)}
    cr, cw = changes(R), changes(W)
    print(f"上次同步：{M.get('synced_at')}（{M.get('direction')}），{M.get('n_files')} 个文件")
    print(f"仓库端自那以后的改动 {len(cr)} 个：")
    for p in sorted(cr):
        print(f"  {cr[p]} {p}")
    print(f"运行副本自那以后的改动 {len(cw)} 个：")
    for p in sorted(cw):
        print(f"  {cw[p]} {p}")
    both = sorted(p for p in set(cr) & set(cw) if R.get(p) != W.get(p))
    if both:
        print(f"两边都改了、而且结果不同的 {len(both)} 个（pull / push 都会拒绝，除非 --force）：")
        for p in both:
            print("  冲突 " + p)
    sys.exit(0)

sys.exit(2)
PY
}

if [ "$cmd" = "status" ]; then
  helper status "$repo_dir" "$win_dir" "$manifest"
  exit 0
fi

# 同一个运行副本同一时间只允许一个同步：锁文件放在 WSL 的临时目录（Windows 盘上 flock 不可靠）
lock_key=$(printf '%s' "$(realpath -m "$win_dir")" | sha256sum | cut -c1-16)
lock_file="${QM_SYNC_LOCK_DIR:-${TMPDIR:-/tmp}}/qm_frontend_sync_${lock_key}.lock"
exec 9>"$lock_file"
flock -n 9 || { echo "另一个同步正在进行（锁 $lock_file），这次没有做任何改动。" >&2; exit 5; }

echo "== $cmd：$src → $dst"
set +e
helper plan "$src" "$dst" "$manifest" "$repo_dir" "$force"
rc=$?
set -e
[ $rc -eq 0 ] || exit $rc
if [ $dry -eq 1 ]; then
  echo "--dry-run：没有改动任何文件。"
  exit 0
fi

mkdir -p "$dst"
rsync -r -c -t --delete --chmod=D755,F644 \
  --exclude='node_modules/' --exclude='dist/' --exclude='.claude/' \
  --exclude='tsconfig.tsbuildinfo' --exclude="/$MANIFEST_NAME" --exclude='/.qm_sync_manifest.*.tmp' \
  "$src/" "$dst/"
helper record "$src" "$dst" "$manifest" "$repo_dir" "$win_dir" "$cmd"
