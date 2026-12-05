#!/bin/bash
# 手机 App 后端的安装脚本（草稿）。默认只打印将要做什么，什么都不改；加 --apply 才真的做。
# 用法：bash deploy/mobile/install.sh [--apply] [--with-patches]
# 它做的事（--apply 时）：
#   1. 检查前置条件，有一条不满足就停；
#   2. 把两个单元文件复制到 ~/.config/systemd/user/，daemon-reload；
#   3. 只有加了 --with-patches 才给 qm-t035 的夜间脚本打补丁（先 --dry-run -F0 检查能不能一字不差地打上）。
#      本仓库里的三处（V2 增量、账本冻结之后触发导出，导出之后发心跳）APP-B6 起是正常提交，默认关，不再打补丁。
# 它不做的事，永远不做：
#   - 不改 crontab（只有站长能改；建议的行在 docs/v2/ledger_early_freeze.md）；
#   - 不建开关文件 ~/qm_app/export.enabled，不建秘密文件，不启动、不 enable 任何单元：这些由站长本人做；
#   - 不碰任何 qm-* 生产单元，不重启守护进程。
# 必须从 qmv2-integration 检出运行：网关和冻结任务要用同一份账本代码。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
HERE=$REPO/deploy/mobile
APPLY=0; PATCHES=0
for a in "$@"; do
  case "$a" in
    --apply) APPLY=1;;
    --with-patches) PATCHES=1;;
    -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0;;
    *) echo "不认识的参数：$a" >&2; exit 2;;
  esac
done
UNIT_DIR=${QMM_UNIT_DIR:-$HOME/.config/systemd/user}
CFG_DIR=${QMM_CFG_DIR:-$HOME/.config/qmm}
EXPECT_REPO=${QMM_EXPECT_REPO:-/home/lenovo/projects/qmv2-integration}
T035=${QMM_T035:-/home/lenovo/projects/qm-t035}
SYSTEMCTL=${QMM_SYSTEMCTL:-systemctl}
FAIL=0

say()  { echo "$*"; }
ok()   { say "  [满足] $*"; }
bad()  { say "  [不满足] $*"; FAIL=1; }
run()  { if [ "$APPLY" = 1 ]; then say "  执行：$*"; "$@"; else say "  将执行：$*"; fi; }

say "== 模式：$([ "$APPLY" = 1 ] && echo '真的执行（--apply）' || echo '只打印，不改任何东西（默认）')"
say "== 前置条件"
[ "$REPO" = "$EXPECT_REPO" ] && ok "从 $EXPECT_REPO 运行" || bad "要从 $EXPECT_REPO 运行，现在是 $REPO"
[ -f "$CFG_DIR/JUDGE_PASSED" ] && ok "Judge 已通过（$CFG_DIR/JUDGE_PASSED 存在）" || bad "没有 $CFG_DIR/JUDGE_PASSED：Judge 通过、站长同意之后，由站长本人建这个空文件"
if [ -f "$CFG_DIR/gateway.env" ]; then
  [ "$(stat -c %a "$CFG_DIR/gateway.env")" = 600 ] && ok "gateway.env 存在，权限 600" || bad "gateway.env 的权限不是 600"
  for k in QM_MOBILE_EXPORT_ROOT QM_DECISION_LEDGER_DIR QM_MOBILE_GW_STATE; do
    grep -q "^$k=." "$CFG_DIR/gateway.env" && ok "gateway.env 里有 $k" || bad "gateway.env 里没有 $k"
  done
else
  bad "没有 $CFG_DIR/gateway.env（照 deploy/mobile/gateway.env.example 建，权限 600）"
fi
[ -d "$CFG_DIR" ] && [ "$(stat -c %a "$CFG_DIR")" = 700 ] && ok "$CFG_DIR 权限 700" || bad "$CFG_DIR 不存在或权限不是 700"
for f in heartbeat_nightly.url heartbeat_export.url; do
  if [ -f "$CFG_DIR/$f" ]; then
    [ "$(stat -c %a "$CFG_DIR/$f")" = 600 ] && ok "$f 存在，权限 600（内容不看、不打印）" || bad "$f 的权限不是 600"
  else
    say "  [提示] 没有 $CFG_DIR/$f：这一路心跳不会发。要用的话由站长本人建"
  fi
done
# D7：网关自己终止 TLS，单元文件写死了这两个路径。证书由站长生成（user/README.md 第 2 步）。
# 只看：是不是普通文件、不是符号链接、当前用户能不能读、私钥的权限（600 或 400）和属主。不读内容（Judge GW-D7 P3-8）
TLS_DIR=$CFG_DIR/tls
tls_file() {   # tls_file <文件名> <1 = 私钥>
  local f=$TLS_DIR/$1 m
  if [ -L "$f" ]; then bad "$1 是符号链接：证书和私钥要放真文件（gen_ca.sh 生成的就是），链接的权限看不出目标文件的权限"; return; fi
  if [ ! -f "$f" ]; then bad "没有 $f（由站长本人运行 deploy/mobile/user/gen_ca.sh 生成）"; return; fi
  if [ ! -r "$f" ]; then bad "$1 当前用户读不了：网关以当前用户运行，会起不来"; return; fi
  if [ "$2" = 1 ]; then
    m=$(stat -c %a "$f")
    case "$m" in 600|400) ;; *) bad "$1 的权限是 $m，要是 600 或 400"; return;; esac
    [ "$(stat -c %u "$f")" = "$(id -u)" ] || { bad "$1 的属主不是当前用户"; return; }
    ok "$1 存在，权限 $m，属主是当前用户（内容不看）"
  else
    ok "$1 存在，当前用户能读（内容不看）"
  fi
}
tls_file server.crt 0
tls_file server.key 1
[ -f "$REPO/quantmind/v2/mobile_gw/__main__.py" ] && [ -f "$REPO/quantmind/v2/mobile_export/__main__.py" ] && ok "代码已合入这个检出" || bad "这个检出里没有网关或导出的代码"

if [ "$FAIL" = 1 ]; then
  say "== 前置条件没有全部满足。$([ "$APPLY" = 1 ] && echo '什么都没有做。' || echo '下面仍然打印将要执行的动作，供过目。')"
  [ "$APPLY" = 1 ] && exit 3
fi

say "== 补丁（$([ "$PATCHES" = 1 ] && echo '--with-patches：会打' || echo '没有 --with-patches：只检查，不打')）"
check_patch() {   # check_patch <目标检出> <补丁文件>。-F0：上下文一行都不许对不上（不许模糊匹配，Judge B4 的 C5）
  if patch -p1 -F0 --dry-run --silent -d "$1" < "$2" >/dev/null 2>&1; then say "  [能干净打上] $(basename "$2") → $1"; return 0; fi
  if patch -p1 -F0 -R --dry-run --silent -d "$1" < "$2" >/dev/null 2>&1; then say "  [已经打过] $(basename "$2")"; return 1; fi
  say "  [打不上] $(basename "$2") → $1：目标文件不在，或和生成补丁时不一样了（要重新生成补丁）"
  [ "$PATCHES" = 1 ] && FAIL=1      # 只是检查的时候不算失败；真要打补丁而打不上才停
  return 1
}
PAIRS=("$T035:qm-t035_cron_daily_shadow.patch")          # 只剩 qm-t035 这一个：本仓库里的三处已是正常提交（Judge B4 的 C4）
TODO=()
for pair in "${PAIRS[@]}"; do
  dir=${pair%%:*}; pf=$HERE/patches/${pair#*:}
  check_patch "$dir" "$pf" && TODO+=("$pair")
done
# 先全部检查完，有一个打不上就什么都不做：连单元文件都不装、不 daemon-reload（Judge B6 知情项 4）
if [ "$PATCHES" = 1 ] && [ "$FAIL" = 1 ] && [ "$APPLY" = 1 ]; then
  say "== 有补丁打不上，一个都没有打，单元文件也没有装。"
  exit 4
fi

say "== 单元文件"
run mkdir -p "$UNIT_DIR"
run install -m 644 "$HERE/qmm-gateway.service" "$UNIT_DIR/qmm-gateway.service"
run install -m 644 "$HERE/qmm-export.service" "$UNIT_DIR/qmm-export.service"
run "$SYSTEMCTL" --user daemon-reload

if [ "$PATCHES" = 1 ]; then
  say "== 打补丁"
  for pair in "${TODO[@]}"; do
    dir=${pair%%:*}; pf=$HERE/patches/${pair#*:}
    run patch -p1 -F0 -d "$dir" -i "$pf"
  done
fi

say "== 剩下的由站长本人做（本脚本不做）"
say "  1. 手工导出一次并复核：QM_MOBILE_EXPORT=1 QM_MOBILE_EXPORT_ROOT=<临时目录> QM_MOBILE_EXPORT_ALLOW_ROOT=<临时目录的上级> python -m quantmind.v2.mobile_export run；再 verify"
say "  2. 打开导出开关：mkdir -p ~/qm_app && touch ~/qm_app/export.enabled   （回滚：删掉这个文件）"
say "  3. Tailscale 访问规则：只放行手机到这台电脑的 8791，其余一律拒绝。写法、粘贴位置、验证方法见 deploy/mobile/user/README.md 第 4 步（A4）"
say "  4. 启动网关：systemctl --user enable --now qmm-gateway.service   （回滚：systemctl --user disable --now qmm-gateway.service）"
say "     网关监听 100.76.31.31:8791，自己终止 TLS 1.3；启动前等 tailscale0 上出现这个地址，最多 120 秒"
say "  5. 配对：在自己的终端里 QM_MOBILE_GW_STATE=… python -m quantmind.v2.mobile_gw pair   （输出不要贴进任何对话）"
say "  6. crontab 只有站长能改。建议的那一行见 docs/v2/ledger_early_freeze.md"
say "  7. 当晚验证：导出在后台跑的时候 flock -n /tmp/qm_daily_shadow.lock true 要成功；cron.log 里不因为导出出现 already running"
exit 0
