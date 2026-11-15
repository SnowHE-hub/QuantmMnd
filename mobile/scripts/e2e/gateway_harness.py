"""手机客户端端到端联调用的网关。只用临时目录里的合成数据，不碰任何生产路径。

- 代码取自 git archive 导出到临时目录的后端分支副本，不是任何工作树；
- 账本、快照、网关状态三个目录都显式指定为 mkdtemp 出来的临时目录（后端 B3 起没有缺省值）；
  起之前先过后端自己的 check_config：账本目录落在生产数据目录下就拒绝，这里从不给 production_ledger；
- 只监听 127.0.0.1；
- 两个网关共用同一份合成数据，时钟不同：A 的时钟是合成世界的"现在"，B 的时钟是几天之后（用来看过期）。

用法：
  python gateway_harness.py <后端副本目录> <端口A> <端口B> <信息文件>

可选（给模拟器里的应用联调用）：设了下面三个环境变量，就再起第三个网关，带 TLS、用真实时钟。
  QM_E2E_TLS_CERT、QM_E2E_TLS_KEY   测试证书和私钥（仓库之外，make_test_ca.sh 生成的 server.pem / server.key）
  QM_E2E_TLS_PORT                   端口
  QM_E2E_CTL                        控制文件。往里写一行命令，网关照做后把文件清空：
                                      revoke    吊销已配对的全部设备
                                      paircode  重新生成一个配对码（写进信息文件的 pairing_code_live）
                                      export    用 LATER 那个时刻重新导出一次快照（记录之后再导出，决策日志里就有刚记的那几条）
  QM_E2E_UC_PORT                    再起一个用户链模式的网关（时钟同 A）。同一个幂等编号内容不同时，它返回第一次的结果
  QM_E2E_HOLDINGS=1                 （后端 B5 起）给网关配上持仓比例版：在 /dev/shm 下的临时目录里，用后端测试夹具的假持仓库
                                    （临时目录里现造的 sqlite）和假诊断跑一次一次性任务，生成 users/u01/holdings_ratio.json。
                                    不碰真实持仓库，不碰个人目录（装了审计钩子，碰到就退出）。控制文件多两条命令：
                                      holdings_gone  删掉这份文件（相当于电脑重启后还没重新生成）
                                      holdings       重新生成一次
"""
import json
import os
import sys
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path

SRC = sys.argv[1]
PORT_A, PORT_B = int(sys.argv[2]), int(sys.argv[3])
INFO = Path(sys.argv[4])
sys.dont_write_bytecode = True
sys.path[:0] = [SRC, SRC + "/tests/v2"]
os.chdir(tempfile.gettempdir())

from test_mobile_export import LATER, NOW, D, export, make_world  # noqa: E402

from quantmind.v2.decision_ledger.timing import utcnow  # noqa: E402
from quantmind.v2.mobile_gw.__main__ import serve  # noqa: E402
from quantmind.v2.mobile_gw.app import Config, Gateway, check_config  # noqa: E402
from quantmind.v2.mobile_gw.state import State  # noqa: E402

PERSONAL = str(Path.home() / ".local/share/quantmind/personal")


def _guard(event, args):
    """审计钩子：任何打开、列出、创建个人目录下路径的动作都直接让进程退出（联调绝不碰个人目录）"""
    if event in ("open", "os.listdir", "os.scandir", "os.mkdir", "os.rename", "os.remove", "shutil.rmtree") and args:
        a = args[0]
        if isinstance(a, (str, bytes, os.PathLike)) and os.fsdecode(a).startswith(PERSONAL):
            os._exit(97)


sys.addaudithook(_guard)

# 后端 0b5ef6a 起（W23.1 第 1 条）：网关和持仓任务的命令行入口最先关掉内存转储，金额路由和任务都核对，
# 进程还能转储就不给金额。这个联调脚本自己当入口，所以照样先关掉；旧后端没有这个模块就跳过。
try:
    from quantmind.v2 import nodump  # noqa: E402
except ImportError:
    nodump = None
if nodump is not None and not nodump.disable():
    raise SystemExit("关不掉内存转储：金额版不会生成")

tmp = Path(tempfile.mkdtemp(prefix="qm_e2e_"))
world = make_world(tmp)
export(world)
for p in (world.out_root, world.ledger_dir):
    rp = str(Path(p).resolve())
    assert rp.startswith(str(tmp.resolve())), rp          # 账本和快照都必须在临时目录里
state = State(tmp / "state/qm-mobile")

HOLD = None                                                 # 持仓比例版所在的内存文件系统目录（只在 QM_E2E_HOLDINGS=1 时有）


def make_holdings():
    """用后端测试夹具的假库和假诊断跑一次一次性任务。诊断的行情日改成合成世界的数据日，好让手机按当天判断"""
    from test_mobile_holdings import fake_diagnose
    from quantmind.v2.mobile_holdings import task
    rc, st = task.run(clock=lambda: NOW, diagnose=lambda store, acct: {**fake_diagnose(store, acct), "as_of": D})
    if rc != 0:
        raise SystemExit(f"持仓比例版没有生成：{st}")


if os.environ.get("QM_E2E_HOLDINGS") == "1":
    from conftest import _make_ref
    from quantmind.v2.holdings.store import HoldingsStore
    HOLD = Path(tempfile.mkdtemp(prefix="qm_e2e_hold_", dir="/dev/shm"))
    db = tmp / "fake_store/holdings.sqlite"
    store = HoldingsStore(db, refdata=_make_ref())
    store.create_account("联调假账户", "均衡", capital=100000.0)
    for t, n in (("600000.SH", 1000), ("300750.SZ", 300), ("688981.SH", 200)):
        store.add_lot("联调假账户", ticker=t, buy_date="2026-10-12", shares=n, price=10.0, fees=5.0, rationale="联调", note="联调")
    os.environ.update({"QM_V2_HOLDINGS_DB": str(db), "QM_MOBILE_HOLDINGS_DIR": str(HOLD), "QM_DECISION_LEDGER_DIR": str(tmp / "hold_ledger"),
                       "QM_MOBILE_HOLDINGS": "1", "QM_DECISION_VIEW_LOG": "1"})
    for k in ("QM_MOBILE_HOLDINGS_ACCOUNT",):
        os.environ.pop(k, None)
    make_holdings()


def gw(clock, user_chain=False):
    extra = {"holdings_dir": HOLD} if HOLD is not None else {}
    cfg = Config(snapshots=world.out_root, ledger_dir=world.ledger_dir, state=state, clock=clock,
                 write_per_min=1000, read_per_min=100000, pair_per_hour=1000, user_chain=user_chain, **extra)
    check_config(cfg)                                       # 账本目录指向生产数据目录时这里会抛错，网关起不来
    return Gateway(cfg)


info = {"tmp": str(tmp), "data_date": D, "now": NOW.isoformat(), "later": LATER.isoformat(), "pairing_code": state.new_pairing_code("u01", NOW),
        "port_a": PORT_A, "port_b": PORT_B, "ledger_dir": str(world.ledger_dir), "state_dir": str(tmp / "state/qm-mobile"),
        "holdings_dir": str(HOLD) if HOLD is not None else None}
servers = [serve(gw(lambda: NOW), "127.0.0.1", PORT_A), serve(gw(lambda: LATER), "127.0.0.1", PORT_B)]

if os.environ.get("QM_E2E_UC_PORT"):
    servers.append(serve(gw(lambda: NOW, user_chain=True), "127.0.0.1", int(os.environ["QM_E2E_UC_PORT"])))
    info |= {"port_uc": int(os.environ["QM_E2E_UC_PORT"])}

cert, key, tls_port = os.environ.get("QM_E2E_TLS_CERT"), os.environ.get("QM_E2E_TLS_KEY"), os.environ.get("QM_E2E_TLS_PORT")
SHIFT = [0.0]                                               # 控制文件 shift <秒>：带 TLS 的那个网关的时钟拨多少（check_alarm 的 G 段把模拟器日期拨到应到日时用）


def shifted():
    return utcnow() + timedelta(seconds=SHIFT[0])


if cert and key and tls_port:
    servers.append(serve(gw(shifted), "127.0.0.1", int(tls_port), cert, key))
    info |= {"port_tls": int(tls_port), "pairing_code_live": state.new_pairing_code("u01", shifted())}
    # 生成新码时会清掉"按当时的时钟已经过期"的旧码。真实时钟在合成世界的"现在"之后，所以合成世界的码要在它后面重新生成
    info["pairing_code"] = state.new_pairing_code("u01", NOW)


def write_info():
    INFO.write_text(json.dumps(info), encoding="utf-8")


def control(path: Path):
    while True:
        time.sleep(0.5)
        try:
            cmd = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not cmd:
            continue
        if cmd == "revoke":
            for dev in list(state.devices()):
                state.revoke(dev, utcnow())
        elif cmd.startswith("shift "):
            SHIFT[0] = float(cmd.split()[1])
            info["shift"] = SHIFT[0]
            write_info()
        elif cmd == "paircode":
            info["pairing_code_live"] = state.new_pairing_code("u01", shifted())
            info["pairing_code"] = state.new_pairing_code("u01", NOW)
            write_info()
        elif cmd == "holdings_gone" and HOLD is not None:
            (HOLD / "users/u01/holdings_ratio.json").unlink(missing_ok=True)
            (HOLD / "users/u01/holdings_amounts.json").unlink(missing_ok=True)   # C12：电脑重启后金额版也没有
        elif cmd == "holdings" and HOLD is not None:
            make_holdings()
        elif cmd == "export":
            try:
                export(world, now=LATER)
                info["exports"] = info.get("exports", 0) + 1
            except Exception as e:                          # 导出不成不影响网关继续跑；原因写进信息文件
                info["export_error"] = repr(e)[:300]
            write_info()
        path.write_text("", encoding="utf-8")


for s in servers:
    threading.Thread(target=s.serve_forever, daemon=True).start()
if os.environ.get("QM_E2E_CTL"):
    ctl = Path(os.environ["QM_E2E_CTL"])
    ctl.write_text("", encoding="utf-8")
    threading.Thread(target=control, args=(ctl,), daemon=True).start()
write_info()
print("ready", flush=True)
threading.Event().wait()
