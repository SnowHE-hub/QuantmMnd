"""站长持仓的金额版 ha-1（C12；裁决补充 D3'；预登记 W23；docs/v2/mobile_holdings.md 第 9 节）.

金额全部是合成的，一看就是假的（88888888.88 这一类），只在夹具的假诊断结果里出现。持仓库是夹具现造的假库。
产物写在 /dev/shm 下的临时目录（内存文件系统）。每个测试结束都确认没有打开、列出或创建过真实的个人目录。
网关一侧的测试在 test_mobile_gateway.py 的 C12 一节。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_mobile_export import _touched
from test_mobile_holdings import db, shm  # noqa: F401  夹具：假持仓库、内存文件系统上的临时目录

from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.privacy import PrivacyError, assert_clean
from quantmind.v2.memfs import fs_type, on_memory_fs
from quantmind.v2.mobile_holdings import amounts, ratio, task

REPO = Path(__file__).resolve().parents[2]
AS_OF = "2026-10-23"
NOW = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
# 示例（合成）：代码、名称、动作、规则、市值、股数、均价、持有天数
ROWS = [("600000.SH", "浦发银行", "止损卖出", ["R1_atr_stop"], 88888888.88, 1, 77777777.77, 11),
        ("300750.SZ", "宁德时代", "坚定持有", [], 66666666.66, 1, 99999999.99, 12),
        ("688981.SH", "中芯国际", "分批止盈", ["R3b_tp_ladder"], None, 1, 55555555.55, 13)]
WANT = [{"ticker": "600000.SH", "market_value": "88888888.88", "cost": "77777777.77", "unrealized_pnl": "11111111.11"},
        {"ticker": "300750.SZ", "market_value": "66666666.66", "cost": "99999999.99", "unrealized_pnl": "-33333333.33"},
        {"ticker": "688981.SH", "market_value": None, "cost": "55555555.55", "unrealized_pnl": None}]
TOTAL = "155555555.54"
FAKE = ["88888888.88", "77777777.77", "11111111.11", "66666666.66", "99999999.99", "33333333.33", "55555555.55", TOTAL]
FAKE_DIGITS = [f.split(".")[0] for f in FAKE]          # 整数部分也不许出现：截掉小数照样是泄漏
ENVELOPE = {"schema_version", "status", "reason", "as_of", "generated_at", "source", "data"}


def leaks(blob: bytes) -> list[str]:
    return [f for f in FAKE + FAKE_DIGITS if f.encode() in blob]


@pytest.fixture(autouse=True)
def no_personal_dir(monkeypatch):
    for k in ("QM_MOBILE_HOLDINGS", "QM_MOBILE_HOLDINGS_DIR", "QM_MOBILE_HOLDINGS_ACCOUNT", "QM_DECISION_VIEW_LOG", "QM_V2_HOLDINGS_DB",
              "QM_MOBILE_HOLDINGS_AMOUNTS"):
        monkeypatch.delenv(k, raising=False)
    _touched.clear()
    yield
    assert _touched == []


@pytest.fixture
def world(tmp_path, shm, db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(db))
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm / "out"))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    monkeypatch.setenv("QM_MOBILE_HOLDINGS", "1")
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_AMOUNTS", "1")
    u = shm / "out/users/u01"
    return {"out": shm / "out", "led": tmp_path / "led", "db": db, "u": u, "ratio": u / "holdings_ratio.json", "amounts": u / "holdings_amounts.json"}


def diag_of(rows=ROWS, as_of=AS_OF) -> dict:
    """假的诊断结果：带着股数、均价、现价、市值、浮盈这些不该进账本和比例版的字段。"""
    out = []
    for t, name, act, rules, mv, sh, avg, hd in rows:
        out.append({"ticker": t, "name": name, "action": act, "triggered_rules": rules,
                    "position": {"shares": sh, "avg_cost": avg, "close": mv, "market_value": mv, "unrealized_pnl": None if mv is None else mv - avg * sh,
                                 "holding_days": hd, "weight": 0.5}})
    return {"as_of": as_of, "holdings": out}


def fake_diag(store, account):
    return diag_of()


def go(**kw):
    return task.run(clock=lambda: NOW, diagnose=kw.pop("diagnose", fake_diag), **kw)


def no_float(s):
    raise AssertionError(f"金额不许是 JSON 数字：{s}")


def page_and_raw(d: dict) -> tuple[dict, bytes]:
    p = ratio.build_page(d)
    return p, vw.page_bytes(p)


# ---------------------------------------------------------------------------- 字段、单位、写法、和比例版对上
def test_c12_amounts_file_fields_units_and_pairing(world):
    rc, st = go()
    assert rc == 0 and set(st) == {"status", "published", "as_of", "sha256", "amounts"} and st["amounts"] == "ok" and st["published"]
    u = world["u"]
    assert sorted(x.name for x in u.iterdir()) == ["holdings_amounts.json", "holdings_ratio.json", "last_run.json"]
    assert all(x.stat().st_mode & 0o777 == 0o600 for x in u.iterdir()) and u.stat().st_mode & 0o777 == 0o700 and on_memory_fs(world["amounts"])
    rdoc = json.loads(world["ratio"].read_bytes())
    raw = world["amounts"].read_bytes()
    doc = json.loads(raw, parse_float=no_float)                         # 文件里没有任何 JSON 小数：金额全是字符串
    assert set(doc) == ENVELOPE and (doc["status"], doc["reason"], doc["as_of"], doc["schema_version"]) == ("ok", None, AS_OF, 1)
    assert "ha-1" in doc["source"]
    d = doc["data"]
    assert set(d) == set(amounts.DATA_KEYS)                              # 文件按键排序写出；键恰好是这些
    assert (d["format"], d["currency"], d["scale"], d["as_of"]) == ("ha-1", "CNY", 2, AS_OF)
    assert d["ratio_page_sha256"] == hashlib.sha256(rdoc["data"]["page_raw"].encode("utf-8")).hexdigest()
    assert d["holdings"] == WANT and d["total_market_value"] == TOTAL
    assert [r["ticker"] for r in d["holdings"]] == [r["ticker"] for r in rdoc["data"]["page"]["holdings"]]
    assert [r["weight_pct"] for r in rdoc["data"]["page"]["holdings"]] == [57.1, 42.9, None]
    for r in d["holdings"]:
        assert set(r) == set(amounts.ROW_KEYS)
        for k in amounts.ROW_KEYS[1:]:
            assert r[k] is None or (isinstance(r[k], str) and amounts.AMOUNT_RE.match(r[k])), (k, r[k])
        if r["market_value"] and r["cost"]:
            assert Decimal(r["market_value"]) - Decimal(r["cost"]) == Decimal(r["unrealized_pnl"])           # 三列恒等
    assert sum(Decimal(r["market_value"]) for r in d["holdings"] if r["market_value"]) == Decimal(TOTAL)      # 各行相加恰好是总市值
    for word in (b"shares", b"avg_cost", b"close", b"capital", b"weight", b"account"):
        assert word not in raw, word                                     # 只有规定的四列和总市值
    last = json.loads((u / "last_run.json").read_text())
    assert last == {"at": last["at"], "rc": 0, **st} and leaks(json.dumps(last).encode()) == []


def test_c12_fixed_point_is_decimal_half_up_not_float():
    assert amounts.amount(2.675) == "2.68" and round(2.675, 2) == 2.67              # 浮点的 round 会差一分
    assert amounts.amount(1.005) == "1.01" and f"{1.005:.2f}" == "1.00"
    assert amounts.amount(0.125) == "0.13" and amounts.amount(0.1 + 0.2) == "0.30" and amounts.amount(12) == "12.00"
    assert amounts.amount(-0.004) == "0.00" and amounts.amount(-0.005) == "-0.01" and amounts.amount(0) == "0.00"
    assert amounts.amount(9999999999999.99) == "9999999999999.99"
    for bad in (None, "1.00", True, float("nan"), float("inf"), [1]):
        assert amounts.amount(bad) is None
    for big in (1e13, -1e13, 10 ** 15):
        with pytest.raises(amounts.AmountsError):
            amounts.amount(big)
    rows = [(f"60000{i}.SH", "示例", "坚定持有", [], 0.105, 1, 2.675, 1) for i in range(3)]
    p, raw = page_and_raw(diag_of(rows))
    data = amounts.build(diag_of(rows), p, raw)
    assert [r["market_value"] for r in data["holdings"]] == ["0.11"] * 3 and data["total_market_value"] == "0.33"     # 先到分再相加
    assert [r["cost"] for r in data["holdings"]] == ["2.68"] * 3 and [r["unrealized_pnl"] for r in data["holdings"]] == ["-2.57"] * 3
    rows = [("600000.SH", "示例", "坚定持有", [], 1.005, 3, 0.1, 1)]       # 成本在十进制上相乘：0.1 × 3 = 0.30
    p, raw = page_and_raw(diag_of(rows))
    assert amounts.build(diag_of(rows), p, raw)["holdings"][0] == {"ticker": "600000.SH", "market_value": "1.01", "cost": "0.30", "unrealized_pnl": "0.71"}
    p, raw = page_and_raw(diag_of([]))
    assert amounts.build(diag_of([]), p, raw)["total_market_value"] == "0.00"        # 没有持仓：0.00
    rows = [("600000.SH", "示例", "坚定持有", [], None, 1, 5.0, 1), ("600001.SH", "示例", "坚定持有", [], 0.0, 1, 5.0, 1)]
    p, raw = page_and_raw(diag_of(rows))
    data = amounts.build(diag_of(rows), p, raw)
    assert data["total_market_value"] is None and [r["market_value"] for r in data["holdings"]] == [None, None]      # 全都没有市值：总市值为空


def _good():
    d = diag_of()
    p, raw = page_and_raw(d)
    return amounts.build(d, p, raw), p, raw


def test_c12_check_refuses_malformed_amounts():
    data, p, raw = _good()
    amounts.check(data, p, raw)

    def row(i, **kw):
        x = json.loads(json.dumps(data))
        x["holdings"][i] |= kw
        return x
    bad = [data | {"shares": "1"}, {k: v for k, v in data.items() if k != "scale"}, dict(reversed(list(data.items()))),
           data | {"format": "ha-2"}, data | {"currency": "USD"}, data | {"scale": 3}, data | {"as_of": "2026-10-24"},
           data | {"ratio_page_sha256": "0" * 64}, data | {"ratio_page_sha256": data["ratio_page_sha256"].upper()},
           data | {"total_market_value": "155555555.55"}, data | {"total_market_value": None}, data | {"total_market_value": 155555555.54},
           data | {"holdings": data["holdings"][:2]}, data | {"holdings": [data["holdings"][1], data["holdings"][0], data["holdings"][2]]},
           row(0, market_value=88888888.88), row(0, market_value="88,888,888.88"), row(0, market_value="8.888888888e7"), row(0, market_value="+88888888.88"),
           row(0, market_value="88888888.9"), row(0, market_value="88888888.880"), row(0, market_value=" 88888888.88"), row(0, market_value="088888888.88"),
           row(0, market_value="-88888888.88"), row(0, cost="-77777777.77"), row(2, cost="-0.00"), row(0, market_value="0.00", unrealized_pnl="-77777777.77"),
           row(0, unrealized_pnl="11111111.12"), row(2, unrealized_pnl="0.00"), row(0, shares="1"), row(0, ticker="600001.SH"),
           row(0, market_value="99999999999999.00")]
    for i, b in enumerate(bad):
        with pytest.raises(amounts.AmountsError) as ei:
            amounts.check(b, p, raw)
        assert not re.search(r"\d{3}", str(ei.value)), (i, str(ei.value))           # 消息是固定的说明，不带金额
    with pytest.raises(amounts.AmountsError):
        amounts.check(data, p | {"as_of": "2026-10-24"}, raw)
    with pytest.raises(amounts.AmountsError):
        amounts.check(data, p, raw + b" ")                                             # 不是同一版比例版


# ---------------------------------------------------------------------------- 旧客户端：比例版和事件一个字节都不变
def test_c12_ratio_file_and_view_event_unchanged_with_amounts_on(tmp_path, shm, db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(db))
    monkeypatch.setenv("QM_MOBILE_HOLDINGS", "1")
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    got = {}
    for tag in ("off", "on"):
        led = tmp_path / f"led_{tag}"
        (led / "views").mkdir(parents=True)
        (led / "views/.salt").write_bytes(b"\x07" * 32)                 # 同一把盐
        os.chmod(led / "views/.salt", 0o600)
        monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(led))
        monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm / tag))
        if tag == "on":
            monkeypatch.setenv("QM_MOBILE_HOLDINGS_AMOUNTS", "1")
        rc, st = go()
        u = shm / tag / "users/u01"
        got[tag] = {"st": st, "ratio": (u / "holdings_ratio.json").read_bytes(), "files": sorted(x.name for x in u.iterdir()),
                    "events": vw.view_chain(led).read(), "led": b"".join(p.read_bytes() for p in sorted(led.rglob("*")) if p.is_file() and p.name != ".salt")}
        assert rc == 0
    off, on = got["off"], got["on"]
    assert off["ratio"] == on["ratio"]                                   # 比例版文件逐字节相同
    assert off["files"] == ["holdings_ratio.json", "last_run.json"] and on["files"] == ["holdings_amounts.json", "holdings_ratio.json", "last_run.json"]
    keep = ("schema", "kind", "key", "page", "decision_date", "digest", "seq")
    assert [{k: e[k] for k in keep} for e in off["events"]] == [{k: e[k] for k in keep} for e in on["events"]] and len(on["events"]) == 1
    assert set(on["events"][0]) == {"schema", "kind", "key", "page", "decision_date", "digest", "seq", "recorded_at", "prev_hash", "hash"}
    assert set(off["st"]) == {"status", "published", "as_of", "sha256"} and off["st"]["sha256"] == on["st"]["sha256"]       # 开关没开：状态行与以前逐字相同
    doc = json.loads(on["ratio"])                                         # 旧客户端的白名单：外层、data、页面、行的键都没有多
    assert set(doc) == ENVELOPE and set(doc["data"]) == {"page", "page_raw", "view", "items", "recordable", "notes"}
    assert all(set(r) == set(ratio.ROW_KEYS) for r in doc["data"]["page"]["holdings"]) and set(doc["data"]["page"]) == set(ratio.PAGE_KEYS)
    assert leaks(on["ratio"]) == [] and leaks(on["led"]) == [] and leaks(off["led"]) == []


def test_c12_switch_off_removes_the_amounts_file(world, monkeypatch):
    assert go()[1]["amounts"] == "ok" and world["amounts"].exists()
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_AMOUNTS")
    rc, st = go()
    assert rc == 0 and "amounts" not in st and not world["amounts"].exists() and world["ratio"].exists()      # 关掉之后跑一次：金额版没了
    assert "amounts" not in json.loads((world["u"] / "last_run.json").read_text())
    for v in ("0", "true", "yes", ""):
        monkeypatch.setenv("QM_MOBILE_HOLDINGS_AMOUNTS", v)
        assert "amounts" not in go()[1] and not world["amounts"].exists()
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_AMOUNTS", "1")
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(world["db"].parent / "absent.sqlite"))      # 持仓库还没有建：金额版是 missing，与比例版同一句原因
    rc, st = go()
    doc = json.loads(world["amounts"].read_bytes())
    assert rc == 0 and st["amounts"] == "missing" and (doc["status"], doc["data"]) == ("missing", None) and "尚未创建" in doc["reason"]


# ---------------------------------------------------------------------------- 账本：边界断言为主，隐私闸照旧
def test_c12_ledger_boundary_guard(world):
    assert go()[0] == 0
    led = b"".join(p.read_bytes() for p in world["led"].rglob("*") if p.is_file() and p.name != ".salt")
    assert led and leaks(led) == []                                      # 账本目录里 0 个金额，整数部分也没有
    data, p, raw = _good()
    amounts.assert_absent(raw, data)
    amounts.assert_absent(json.dumps({"generated_at": "2026-11-20T22:00:00.000000+08:00", "w": 0.0, "x": 57.1}), data | {"total_market_value": "0.00"})
    for blob in ('{"key":"view:diagnosis_ratio:2026-10-23:ab88888888.88"}', '{"note":"浮亏 -33333333.33"}', b'{"x": 155555555.54}'):
        with pytest.raises(amounts.AmountsError) as ei:
            amounts.assert_absent(blob, data)
        assert leaks(str(ei.value).encode()) == []
    # 隐私闸放过的小额：名称里恰好带着与这一行金额相同的数。比例版本身过得了检查，边界断言拦下，什么都不写
    rows = [("600000.SH", "示例8888.88", "坚定持有", [], 8888.88, 1, 7777.77, 3)]
    d = diag_of(rows)
    assert ratio.build_page(d)["holdings"][0]["name"] == "示例8888.88"
    assert_clean({"name": "示例8888.88"})
    shutil_rm(world["u"])
    rc, st = go(diagnose=lambda s, a: d)
    assert rc == 3 and st == {"status": "failed", "published": False, "error": "AmountsError"}
    assert not world["ratio"].exists() and not world["amounts"].exists()
    assert len(vw.view_chain(world["led"]).read()) == 1                  # 只有上面那次正常运行的事件，这一版没有记


def shutil_rm(d: Path) -> None:
    for x in d.iterdir():
        x.unlink()


def test_c12_privacy_gate_still_blocks_large_amounts(tmp_path):
    for v in FAKE + ["-33333333.33"]:
        with pytest.raises((PrivacyError, ValueError)):
            assert_clean({"total_market_value": v})
    c = vw.view_chain(tmp_path / "led")
    with pytest.raises((PrivacyError, ValueError)):
        c.append({"kind": "view", "key": "k", "page": "diagnosis_ratio", "decision_date": AS_OF, "digest": "a" * 64, "note": "总市值 " + TOTAL})
    assert not c.path.exists() or c.read() == []
    assert_clean({"x": "8888.88"})                                       # 已知放过：小额。所以账本这一侧以边界断言为主
    with pytest.raises(amounts.AmountsError):
        amounts.assert_absent('{"x":"8888.88"}', {"holdings": [{"market_value": "8888.88"}], "total_market_value": "8888.88"})


# ---------------------------------------------------------------------------- 失败、输出、异常
def test_c12_amounts_failure_keeps_the_ratio_view(world, monkeypatch):
    rows = [("600000.SH", "浦发银行", "坚定持有", [], 1e14, 1, 5.0, 3)]     # 超上限：金额版 failed，比例版照常
    rc, st = go(diagnose=lambda s, a: diag_of(rows))
    doc = json.loads(world["amounts"].read_bytes())
    assert rc == 0 and st["published"] and (st["amounts"], st["amounts_error"]) == ("failed", "AmountsError")
    assert (doc["status"], doc["data"], doc["reason"]) == ("failed", None, task.AMOUNTS_FAILED)
    assert json.loads(world["ratio"].read_bytes())["data"]["page"]["holdings"][0]["weight_pct"] == 100.0
    assert b"100000000000000" not in world["amounts"].read_bytes() + (world["u"] / "last_run.json").read_bytes()
    assert go()[1]["amounts"] == "ok"
    real = task._write

    def full(d, name, data):
        if name == task.AMOUNTS_FILE:
            raise OSError(28, "No space left on device")
        return real(d, name, data)
    monkeypatch.setattr(task, "_write", full)                            # 金额版写不成：旧的也删掉，不留下对不上的一对
    rc, st = go(diagnose=lambda s, a: diag_of(ROWS[:2]))
    assert rc == 0 and st["published"] and (st["amounts"], st["amounts_error"]) == ("failed", "OSError") and not world["amounts"].exists()
    assert len(json.loads(world["ratio"].read_bytes())["data"]["page"]["holdings"]) == 2


def test_c12_task_output_and_errors_carry_no_amounts(world, capsys, monkeypatch):
    from quantmind.v2.mobile_holdings import __main__ as hmain

    class FakeStore:
        def list_accounts(self):
            return [{"name": "示例账户"}]
    monkeypatch.setattr(task, "_open_store", FakeStore)
    monkeypatch.setattr(task, "_diagnose", fake_diag)
    assert hmain.main(["run"]) == 0                                      # 命令行：标准输出只有一行状态
    out = capsys.readouterr()
    st = json.loads(out.out)
    assert st["amounts"] == "ok" and leaks((out.out + out.err).encode()) == [] and world["amounts"].exists()

    def leaky(store, account):
        raise RuntimeError(f"总市值 {TOTAL}，市值 {FAKE[0]}")
    rc, st = go(diagnose=leaky)
    blob = json.dumps(st).encode() + (world["u"] / "last_run.json").read_bytes()
    assert rc == 3 and st["error"] == "RuntimeError" and leaks(blob) == []

    def leaky_build(diag, page, raw):
        raise ValueError(f"市值 {FAKE[0]} 成本 {FAKE[1]}")
    monkeypatch.setattr(amounts, "build", leaky_build)
    rc, st = go()
    blob = json.dumps(st).encode() + (world["u"] / "last_run.json").read_bytes() + world["amounts"].read_bytes() + capsys.readouterr().out.encode()
    assert rc == 0 and (st["amounts"], st["amounts_error"]) == ("failed", "ValueError") and leaks(blob) == []
    src = (REPO / "quantmind/v2/mobile_holdings/amounts.py").read_text(encoding="utf-8")
    for bad in ("print(", "logging", "traceback", "sys.stderr", "breakpoint"):
        assert bad not in src, bad                                       # 金额模块没有任何调试输出


def test_c12_amounts_only_on_memory_fs(world, tmp_path, monkeypatch):
    def boom(*a):
        raise AssertionError("目标不对就不该打开持仓库")
    disk = tmp_path / "on_disk"
    assert fs_type(tmp_path) not in ("tmpfs", "ramfs")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(disk))
    rc, st = task.run(open_store=boom, diagnose=boom)
    assert rc == 2 and "内存文件系统" in st["reason"] and not disk.exists()
    world["out"].parent.joinpath("lnk").symlink_to(disk)                # 内存文件系统上的符号链接指向磁盘：同样拒绝
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(world["out"].parent / "lnk" / "out"))
    assert task.run(open_store=boom, diagnose=boom)[0] == 2 and not disk.exists()
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(world["out"]))
    assert go()[0] == 0
    on_disk = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and not p.is_symlink())
    assert leaks(on_disk) == []                                          # 磁盘上（持仓库旁边、账本、临时目录）一个金额都没有
    has = [p.name for p in world["out"].rglob("*") if p.is_file() and leaks(p.read_bytes())]
    assert has == ["holdings_amounts.json"] and on_memory_fs(world["amounts"])      # 金额只在内存文件系统上的这一个文件里


# ---------------------------------------------------------------------------- 推送：后端没有推送，心跳不带正文
NET = ("urllib", "http.client", "requests", "httpx", "socket", "smtplib", "ntfy", "aiohttp", "websocket")


def test_c12_push_and_heartbeat_carry_no_amounts():
    for rel in ("quantmind/v2/mobile_holdings", "quantmind/v2/mobile_gw"):
        for p in (REPO / rel).glob("*.py"):
            imports = [x for x in p.read_text(encoding="utf-8").splitlines() if x.lstrip().startswith(("import ", "from "))]
            assert not [x for x in imports if any(n in x for n in NET)], p.name          # 不联网：没有能把金额推出去的东西
    import inspect

    from quantmind.v2.mobile_gw import app as gwapp
    names = set(re.findall(r'"(me/[a-z_/]+|owner/[a-z_/]+|sync/[a-z_/]+|pair)", self\.h_', inspect.getsource(gwapp.Gateway.__init__)))
    assert names == {"pair", "sync/latest", "sync/g/index", "sync/g/file", "me/seen", "me/actions", "me/chain/head", "me/holdings_ratio",
                     "me/holdings_amounts", "owner/devices/revoke"}                     # 没有推送、通知一类的路由
    sh = (REPO / "scripts/v2/mobile_export.sh").read_text(encoding="utf-8")
    beats = [x for x in sh.splitlines() if "curl" in x and not x.lstrip().startswith("#")]
    assert beats and all("-o /dev/null" in x for x in beats)
    for x in beats:                                                       # 心跳只发一个不带正文的请求
        for flag in (" -d ", "--data", " -F ", "--form", " -T ", "--upload", "-X POST", "holdings", "@"):
            assert flag not in x, flag
    for root in ("quantmind/v2", "scripts/v2", "deploy/mobile"):
        for p in (REPO / root).rglob("*"):
            if not p.is_file() or p.suffix not in (".py", ".sh", ".service", ".timer", ".patch", ".example"):
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            if "holdings_amounts" not in text and "QM_MOBILE_HOLDINGS_AMOUNTS" not in text:
                continue
            body = text if p.suffix != ".py" else "\n".join(x for x in text.splitlines() if x.lstrip().startswith(("import ", "from ")))
            code = "\n".join(x for x in body.splitlines() if not x.lstrip().startswith("#"))
            for n in NET + ("curl", "wget"):
                assert n not in code, (p.name, n)                         # 碰金额的文件里没有任何发送手段


def test_c12_wrapper_passes_the_amounts_switch(tmp_path):
    script = REPO / "scripts/v2/mobile_holdings.sh"
    fake = tmp_path / "run_unit.sh"
    fake.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$QM_FAKE_OUT"\nexit 0\n')
    (tmp_path / "home").mkdir()
    base = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "QM_LOCK_DIR": str(tmp_path / "locks"), "QM_RUN_UNIT": str(fake),
            "QM_FAKE_OUT": str(tmp_path / "args.txt"), "QM_MOBILE_HOLDINGS": "1", "QM_MOBILE_HOLDINGS_DIR": "/dev/shm/x"}
    for extra, want in (({}, False), ({"QM_MOBILE_HOLDINGS_AMOUNTS": "1"}, True)):
        r = subprocess.run(["bash", str(script)], env=base | extra, capture_output=True, text=True)
        args = (tmp_path / "args.txt").read_text().splitlines()
        assert r.returncode == 0 and ("QM_MOBILE_HOLDINGS_AMOUNTS=1" in args) is want
