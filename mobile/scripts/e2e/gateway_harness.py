"""手机客户端端到端联调用的网关。只用临时目录里的合成数据，不碰任何生产路径。

- 代码取自 git archive 导出到临时目录的后端分支副本，不是任何工作树；
- 账本、快照、网关状态都在 mkdtemp 出来的目录里；Config 是这里显式构造的，
  不走 config_from_env（它的缺省账本目录是生产主链）；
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
"""
import json
import os
import sys
import tempfile
import threading
import time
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
from quantmind.v2.mobile_gw.app import Config, Gateway  # noqa: E402
from quantmind.v2.mobile_gw.state import State  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="qm_e2e_"))
world = make_world(tmp)
export(world)
for p in (world.out_root, world.ledger_dir):
    rp = str(Path(p).resolve())
    assert rp.startswith(str(tmp.resolve())), rp          # 账本和快照都必须在临时目录里
state = State(tmp / "state/qm-mobile")


def gw(clock):
    return Gateway(Config(snapshots=world.out_root, ledger_dir=world.ledger_dir, state=state, clock=clock,
                          write_per_min=1000, read_per_min=100000, pair_per_hour=1000))


info = {"tmp": str(tmp), "data_date": D, "now": NOW.isoformat(), "later": LATER.isoformat(), "pairing_code": state.new_pairing_code("u01", NOW),
        "port_a": PORT_A, "port_b": PORT_B, "ledger_dir": str(world.ledger_dir), "state_dir": str(tmp / "state/qm-mobile")}
servers = [serve(gw(lambda: NOW), "127.0.0.1", PORT_A), serve(gw(lambda: LATER), "127.0.0.1", PORT_B)]

cert, key, tls_port = os.environ.get("QM_E2E_TLS_CERT"), os.environ.get("QM_E2E_TLS_KEY"), os.environ.get("QM_E2E_TLS_PORT")
if cert and key and tls_port:
    servers.append(serve(gw(utcnow), "127.0.0.1", int(tls_port), cert, key))
    info |= {"port_tls": int(tls_port), "pairing_code_live": state.new_pairing_code("u01", utcnow())}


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
        elif cmd == "paircode":
            info["pairing_code_live"] = state.new_pairing_code("u01", utcnow())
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
