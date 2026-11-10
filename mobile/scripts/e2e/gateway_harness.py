"""手机客户端端到端联调用的网关。只用临时目录里的合成数据，不碰任何生产路径。

- 代码取自 git archive 导出到临时目录的后端 b2 分支，不是任何工作树；
- 账本、快照、网关状态都在 mkdtemp 出来的目录里；Config 是这里显式构造的，
  不走 config_from_env（它的缺省账本目录是生产主链）；
- 只监听 127.0.0.1；
- 两个网关共用同一份合成数据，时钟不同：A 的时钟是合成世界的"现在"，B 的时钟是几天之后（用来看过期）。
"""
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

SRC = sys.argv[1]
PORT_A, PORT_B = int(sys.argv[2]), int(sys.argv[3])
INFO = Path(sys.argv[4])
sys.dont_write_bytecode = True
sys.path[:0] = [SRC, SRC + "/tests/v2"]
os.chdir(tempfile.gettempdir())

from test_mobile_export import LATER, NOW, D, export, make_world  # noqa: E402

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
    return Gateway(Config(snapshots=world.out_root, ledger_dir=world.ledger_dir, state=state, clock=lambda: clock,
                          write_per_min=1000, read_per_min=100000, pair_per_hour=1000))


code = state.new_pairing_code("u01", NOW)
a = serve(gw(NOW), "127.0.0.1", PORT_A)
b = serve(gw(LATER), "127.0.0.1", PORT_B)
for s in (a, b):
    threading.Thread(target=s.serve_forever, daemon=True).start()
INFO.write_text(json.dumps({"tmp": str(tmp), "data_date": D, "now": NOW.isoformat(), "later": LATER.isoformat(), "pairing_code": code,
                            "port_a": PORT_A, "port_b": PORT_B, "ledger_dir": str(world.ledger_dir)}), encoding="utf-8")
print("ready", flush=True)
threading.Event().wait()
