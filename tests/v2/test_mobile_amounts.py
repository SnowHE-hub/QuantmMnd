"""站长持仓的金额版 ha-1（C12；裁决补充 D3'；预登记 W23、W23.1；docs/v2/mobile_holdings.md 第 9 节）.

金额全部是合成的，一看就是假的（88888888.88 这一类），只在夹具的假诊断结果里出现。持仓库是夹具现造的假库。
产物写在 /dev/shm 下的临时目录（内存文件系统）。每个测试结束都确认没有打开、列出或创建过真实的个人目录。
测试进程本身不调用 prctl（夹具把“关掉内存转储”换成假的）；真的调用在子进程里测。
网关一侧的测试在 test_mobile_gateway.py 的 C12 一节。
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_mobile_export import _touched
from test_mobile_holdings import db, shm  # noqa: F401  夹具：假持仓库、内存文件系统上的临时目录

from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.privacy import PrivacyError, assert_clean
from quantmind.v2.memfs import fs_type, on_memory_fs
from quantmind.v2.mobile_holdings import __main__ as hmain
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
    monkeypatch.setattr(task, "_harden", lambda: True)     # 测试进程不改成不可转储；真的 prctl 在子进程里测
    monkeypatch.setattr(hmain, "harden", lambda: True)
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


def tmp_files(u: Path) -> list[str]:
    return sorted(x.name for x in u.iterdir() if x.name.endswith(".tmp"))


# ---------------------------------------------------------------------------- 字段、单位、写法、定长、和比例版对上
def test_c12_amounts_file_fields_units_and_pairing(world):
    rc, st = go()
    assert rc == 0 and set(st) == {"status", "published", "as_of", "sha256", "amounts"} and st["amounts"] == "ok" and st["published"]
    u = world["u"]
    assert sorted(x.name for x in u.iterdir()) == ["holdings_amounts.json", "holdings_ratio.json", "last_run.json"]
    assert all(x.stat().st_mode & 0o777 == 0o600 for x in u.iterdir()) and u.stat().st_mode & 0o777 == 0o700 and on_memory_fs(world["amounts"])
    rdoc = json.loads(world["ratio"].read_bytes())
    raw = world["amounts"].read_bytes()
    assert len(raw) == 1024 + 192 * 3 and raw.rstrip(b" ").endswith(b"}")              # 定长：只随行数变
    doc = json.loads(raw, parse_float=no_float)                         # 文件里没有任何 JSON 小数：金额全是字符串
    assert set(doc) == ENVELOPE and (doc["status"], doc["reason"], doc["as_of"], doc["schema_version"]) == ("ok", None, AS_OF, 1)
    assert "ha-1" in doc["source"]
    d = doc["data"]
    assert set(d) == set(amounts.DATA_KEYS)                              # 文件按键排序写出；键恰好是这些
    assert (d["format"], d["currency"], d["scale"], d["cost_basis"], d["as_of"]) == ("ha-1", "CNY", 2, "moving_weighted_avg_incl_fees", AS_OF)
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
    for word in (b"shares", b"avg_cost", b"close", b"capital", b'"weight', b"account"):
        assert word not in raw, word                                     # 只有规定的四列和总市值
    last = json.loads((u / "last_run.json").read_text())
    assert last == {"at": last["at"], "rc": 0, **st} and leaks(json.dumps(last).encode()) == []


def test_c12_fixed_length_padding():
    """长度只随行数变：同样三行，金额位数不同，文件一样长；missing、failed 按 0 行算。"""
    sizes = set()
    for scale in (1, 1000, 10 ** 6):
        rows = [(t, n, a, r, None if mv is None else round(mv / scale, 2), sh, round(avg / scale, 2), hd) for t, n, a, r, mv, sh, avg, hd in ROWS]
        d = diag_of(rows)
        p, raw = page_and_raw(d)
        doc = task.envelope("ok", NOW, as_of=AS_OF, data=amounts.build(d, p, raw), source=task.AMOUNTS_SOURCE)
        sizes.add(len(amounts.pad(task._dump(doc), 3)))
    assert sizes == {1024 + 192 * 3}
    for status, reason in (("missing", task.NO_DB), ("failed", task.AMOUNTS_FAILED), ("failed", task.NODUMP_FAILED)):
        assert len(amounts.pad(task._dump(task.envelope(status, NOW, as_of=AS_OF, reason=reason, source=task.AMOUNTS_SOURCE)), 0)) == 1024
    data = _good()[0] | {"holdings": [{"ticker": "600000.SH", "market_value": "9999999999999.99", "cost": "9999999999999.99",
                                                     "unrealized_pnl": "-9999999999999.99"}] * 60}
    assert len(amounts.pad(task._dump(task.envelope("ok", NOW, as_of=AS_OF, data=data, source=task.AMOUNTS_SOURCE)), 60)) == 1024 + 192 * 60      # 最长的写法也放得下
    with pytest.raises(amounts.AmountsError):
        amounts.pad(b"x" * 1025, 0)


def test_c12_fixed_point_is_decimal_half_up_not_float():
    assert amounts.amount(2.675) == "2.68" and round(2.675, 2) == 2.67              # 浮点的 round 会差一分
    assert amounts.amount(1.005) == "1.01" and f"{1.005:.2f}" == "1.00"
    assert amounts.amount(0.125) == "0.13" and amounts.amount(0.1 + 0.2) == "0.30" and amounts.amount(12) == "12.00"
    assert amounts.amount(-0.004) == "0.00" and amounts.amount(-0.005) == "-0.01" and amounts.amount(0) == "0.00" and amounts.amount(-2.675) == "-2.68"
    assert amounts.amount(9999999999999.99) == "9999999999999.99"
    for bad in (None, "1.00", True, float("nan"), float("inf"), [1]):
        assert amounts.amount(bad) is None
    for big in (1e13, -1e13, 10 ** 15, 1e30):
        with pytest.raises(amounts.AmountsError):
            amounts.amount(big)
    with pytest.raises(amounts.AmountsError):
        amounts.to_fen(Decimal("9999999999999.995"))                    # 舍入之后才超上限的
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


def test_c12_pnl_cost_and_sub_cent_rules():
    """M17：浮动盈亏只由已经到分的两列相减；M21：均价为负时成本为空；S-6：市值大于 0 而不到半分的写 0.00，与比例版的占比一致。"""
    rows = [("600000.SH", "示例", "坚定持有", [], 0.006, 1, 0.004, 1),       # 到分后 0.01 − 0.00 = 0.01；拿原值相减是 0.002 → 0.00
            ("600001.SH", "示例", "坚定持有", [], 10.0, 1, -5.0, 1),          # 均价为负：成本为空，浮动盈亏为空
            ("600002.SH", "示例", "坚定持有", [], 0.004, 1, 0.001, 1)]        # 市值不到半分：0.00，比例版有占比
    d = diag_of(rows)
    p, raw = page_and_raw(d)
    data = amounts.build(d, p, raw)
    assert data["holdings"][0] == {"ticker": "600000.SH", "market_value": "0.01", "cost": "0.00", "unrealized_pnl": "0.01"}
    assert data["holdings"][1] == {"ticker": "600001.SH", "market_value": "10.00", "cost": None, "unrealized_pnl": None}
    assert data["holdings"][2] == {"ticker": "600002.SH", "market_value": "0.00", "cost": "0.00", "unrealized_pnl": "0.00"}
    assert p["holdings"][2]["weight_pct"] is not None and data["total_market_value"] == "10.01"
    rng = random.Random(20261115)                                         # 性质：随机合成的行，三条规则恒成立
    for _ in range(300):
        rows = []
        for i in range(rng.randint(1, 6)):
            mv = rng.choice([None, 0.0, -1.0, float("nan"), rng.uniform(0, 0.01), round(rng.uniform(0, 1e7), rng.randint(0, 4)), rng.uniform(0, 1e9)])
            avg = rng.choice([-3.5, 0.0, rng.uniform(0, 500), round(rng.uniform(0, 500), 3), float("inf")])
            rows.append((f"6000{i:02d}.SH", "示例", "坚定持有", [], mv, rng.choice([0, 1, 100, 1.5, 12345]), avg, 1))
        d = diag_of(rows)
        p, raw = page_and_raw(d)
        data = amounts.build(d, p, raw)
        for r, pr, (_, _, _, _, mv, sh, avg, _) in zip(data["holdings"], p["holdings"], rows, strict=True):
            assert (r["market_value"] is None) == (pr["weight_pct"] is None)                          # 比例版有占比，金额版就有市值
            if isinstance(avg, float) and avg < 0 or sh == 0:
                assert r["cost"] is None
            if r["market_value"] is not None and r["cost"] is not None:
                assert Decimal(r["unrealized_pnl"]) == Decimal(r["market_value"]) - Decimal(r["cost"])
            else:
                assert r["unrealized_pnl"] is None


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
           data | {"format": "ha-2"}, data | {"currency": "USD"}, data | {"scale": 3}, data | {"cost_basis": "diluted"}, data | {"as_of": "2026-10-24"},
           data | {"ratio_page_sha256": "0" * 64}, data | {"ratio_page_sha256": data["ratio_page_sha256"].upper()},
           data | {"total_market_value": "155555555.55"}, data | {"total_market_value": None}, data | {"total_market_value": 155555555.54},
           data | {"holdings": data["holdings"][:2]}, data | {"holdings": [data["holdings"][1], data["holdings"][0], data["holdings"][2]]},
           row(0, market_value=88888888.88), row(0, market_value="88,888,888.88"), row(0, market_value="8.888888888e7"), row(0, market_value="+88888888.88"),
           row(0, market_value="88888888.9"), row(0, market_value="88888888.880"), row(0, market_value=" 88888888.88"), row(0, market_value="088888888.88"),
           row(0, market_value="-88888888.88"), row(0, cost="-77777777.77"), row(2, cost="-0.00"), row(0, market_value="0.00"),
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
    (world["u"] / ".holdings_amounts.json.4242.tmp").write_bytes(b'{"market_value":"88888888.88"}')    # 上一次被杀掉时留下的临时文件
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_AMOUNTS")
    rc, st = go()
    assert rc == 0 and "amounts" not in st and not world["amounts"].exists() and world["ratio"].exists()      # 关掉之后跑一次：金额版没了
    assert tmp_files(world["u"]) == [] and "amounts" not in json.loads((world["u"] / "last_run.json").read_text())
    for v in ("0", "true", "yes", ""):
        monkeypatch.setenv("QM_MOBILE_HOLDINGS_AMOUNTS", v)
        assert "amounts" not in go()[1] and not world["amounts"].exists()
    world["amounts"].mkdir()                                             # 那个名字是一个目录：删不掉，但任务不崩，比例版照常
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_AMOUNTS")
    rc, st = go()
    assert rc == 0 and st["published"] and st["amounts_cleanup"] == "IsADirectoryError"
    assert json.loads((world["u"] / "last_run.json").read_text())["amounts_cleanup"] == "IsADirectoryError"
    world["amounts"].rmdir()
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_AMOUNTS", "1")
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(world["db"].parent / "absent.sqlite"))      # 持仓库还没有建：金额版是 missing，与比例版同一句原因
    rc, st = go()
    doc = json.loads(world["amounts"].read_bytes())
    assert rc == 0 and st["amounts"] == "missing" and (doc["status"], doc["data"]) == ("missing", None) and "尚未创建" in doc["reason"]


def test_c12_write_failure_leaves_no_temp_file(world, monkeypatch):
    """B-2：用真的 _write，只让金额版临时文件的 fsync 报 ENOSPC。临时文件当场删掉；比例版照常；关开关之后也不留。"""
    assert go()[1]["amounts"] == "ok"
    real = os.fsync
    hit = []

    def fsync(fd):
        if ".holdings_amounts.json." in os.readlink(f"/proc/self/fd/{fd}"):
            hit.append(fd)
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd)
    monkeypatch.setattr(task.os, "fsync", fsync)
    rc, st = go(diagnose=lambda s, a: diag_of(ROWS[:2]))
    assert hit and rc == 0 and st["published"] and (st["amounts"], st["amounts_error"]) == ("failed", "OSError")
    assert tmp_files(world["u"]) == [] and not world["amounts"].exists()            # 临时文件、旧的金额版都没有了
    assert len(json.loads(world["ratio"].read_bytes())["data"]["page"]["holdings"]) == 2
    on_shm = b"".join(p.read_bytes() for p in world["out"].rglob("*") if p.is_file())
    assert leaks(on_shm) == []                                           # 内存文件系统上 0 个金额
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_AMOUNTS")
    assert go()[0] == 0 and tmp_files(world["u"]) == []
    monkeypatch.setattr(task.os, "fsync", real)
    (world["u"] / ".holdings_amounts.json.77.tmp").write_bytes(b"x")    # 开关开着时，开始运行也先清掉旧的临时文件
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_AMOUNTS", "1")
    assert go()[1]["amounts"] == "ok" and tmp_files(world["u"]) == []


# ---------------------------------------------------------------------------- 账本：结构断言、按数值的边界断言为主，隐私闸照旧
def test_c12_ledger_boundary_guard(world):
    assert go()[0] == 0
    led = b"".join(p.read_bytes() for p in world["led"].rglob("*") if p.is_file() and p.name != ".salt")
    assert led and leaks(led) == []                                      # 账本目录里 0 个金额，整数部分也没有
    data, p, raw = _good()
    s = amounts.secrets(data, diag_of())
    amounts.assert_absent(raw, s)
    amounts.assert_absent({"generated_at": "2026-11-20T22:00:00.000000+08:00", "w": 0.0, "x": 57.1, "days": 11}, s)
    for blob in ('{"key":"view:diagnosis_ratio:2026-10-23:ab88888888.88"}', '{"note":"浮亏 -33333333.33"}', b'{"x": 155555555.54}'):
        with pytest.raises(amounts.AmountsError) as ei:
            amounts.assert_absent(blob, s)
        assert leaks(str(ei.value).encode()) == []
    # 隐私闸放过的小额：名称里恰好带着与这一行金额相同的数。比例版本身过得了检查，边界断言拦下，什么都不写
    rows = [("600000.SH", "示例8888.88", "坚定持有", [], 8888.88, 1, 7777.77, 3)]
    d = diag_of(rows)
    assert ratio.build_page(d)["holdings"][0]["name"] == "示例8888.88"
    assert_clean({"name": "示例8888.88"})
    for x in world["u"].iterdir():
        x.unlink()
    rc, st = go(diagnose=lambda s, a: d)
    assert rc == 3 and st == {"status": "failed", "published": False, "error": "AmountsError"}
    assert not world["ratio"].exists() and not world["amounts"].exists()
    assert len(vw.view_chain(world["led"]).read()) == 1                  # 只有上面那次正常运行的事件，这一版没有记


def test_c12_guard_compares_by_value():
    """S-1：同一个金额的各种写法都按数值拦；形状固定的标识符、持有天数这类 JSON 整数、小整数不误伤。"""
    rows = [("600000.SH", "示例", "坚定持有", [], 1234.501, 1, 1000.0, 3), ("600001.SH", "示例", "坚定持有", [], 12.3, 1, 5.0, 3)]
    d = diag_of(rows)
    p, raw = page_and_raw(d)
    data = amounts.build(d, p, raw)
    assert data["holdings"][0]["market_value"] == "1234.50"
    s = amounts.secrets(data, d)
    hits = ['{"x":"1234.5"}', '{"x":1234.5}', '{"x":"1234.501"}', '{"x":1234.501}', '{"n":"约 1234 元"}', '{"n":"约 1235 元"}', '{"n":"１２３４．５０"}',
            '{"n":"1.2345e3"}', '{"n":"0.12345万"}', '{"n":"1,234.50"}', '{"n":"1 234.5"}', '{"n":"-1234.50"}', '{"x":"1234.0"}', '{"x":"234.50"}',
            '{"page_raw":"{\\"name\\":\\"1234.5\\"}"}', "合计 1234.5 元", '{"x":"12.3"}', '{"x":"7.30"}', '{"x":234.5}',
            '{"n":"浮盈２３４．５"}', '{"n":"浮盈７．３０"}',        # 小额的全角写法：没有整数部分可比，要靠 NFKC 把全角小数点并进来
            '{"holding_days":1234}', '{"weight_pct":12.3}', '{"weight_pct":7.3}', '{"x":12.3}', '{"x":1234}']     # 不在白名单路径上的 JSON 数不论大小都比（W23.3）
    for h in hits:
        with pytest.raises(amounts.AmountsError):
            amounts.assert_absent(h, s)
    big = amounts.secrets({"holdings": [{"market_value": "88888888.88", "cost": None, "unrealized_pnl": None}], "total_market_value": "88888888.88"})
    with pytest.raises(amounts.AmountsError):
        amounts.assert_absent({"days": 88888888}, big)                  # 大于 36500 的 JSON 整数照样比
    with pytest.raises(amounts.AmountsError):
        amounts.assert_absent({"x": "0.8888888888亿"}, big)
    quiet = ['{"d":"2026-10-23","t":"2026-11-20T22:00:00.000000+08:00"}', '{"digest":"' + "1234" * 16 + '"}', '{"id":"pv:1234123412341234:abcdabcdabcd1234"}',
             '{"note":"持有 12 天"}', '{"x":"1234.6"}', '{"x":"123.45"}', '{"w":57.1}', '{"src":"白名单 hr-2"}']
    for q in quiet:
        amounts.assert_absent(q, s)
    # 占比、持有天数只在页面的那两条路径上豁免（W23.3），而且要调用方说明形状（W23.4）
    amounts.assert_absent('{"holdings":[{"holding_days":1234,"weight_pct":12.3}]}', s, shape=amounts.SHAPE_PAGE)
    amounts.assert_absent('{"data":{"page":{"holdings":[{"weight_pct":7.3}]}}}', s, shape=amounts.SHAPE_FILE)
    for h in ('{"holdings":[{"holding_days":1234}]}', '{"holdings":[{"weight_pct":12.3}]}', '{"data":{"page":{"holdings":[{"weight_pct":7.3}]}}}'):
        with pytest.raises(amounts.AmountsError):
            amounts.assert_absent(h, s)                                   # 不说明形状：没有任何豁免
    code = amounts.secrets({"holdings": [{"market_value": "600015.00", "cost": None, "unrealized_pnl": None}], "total_market_value": "600015.00"})
    amounts.assert_absent({"ticker": "600015.SH", "page_raw": '{"ticker":"600015.SH"}'}, code)     # 股票代码是标识符，不扫（W23.2）
    with pytest.raises(amounts.AmountsError):
        amounts.assert_absent({"name": "示例600015"}, code)


def _secrets_of(*vals: str) -> amounts.Secrets:
    return amounts.secrets({"holdings": [{"market_value": v, "cost": None, "unrealized_pnl": None} for v in vals], "total_market_value": None})


def test_c12_guard_exempts_only_whitelisted_paths():
    """S2-1、S2-2、S3-1、S3-2（W23.3 第 2、3 条，W23.4 第 1、2 条）：占比、持有天数、schema_version、名称里的整数只在各自那一条路径上豁免，
    而且“页面在哪里”要调用方说明；同一个数换到别的路径、或者换一种形状说明，就拦。"""
    s = _secrets_of("88.80", "20000.00", "5000.00", "777.00", "36600.00", "1.00")
    pg, fl, ot = amounts.SHAPE_PAGE, amounts.SHAPE_FILE, amounts.SHAPE_OTHER
    row = '{"weight_pct":88.8,"holding_days":20000,"name":"示例20000ETF"}'
    page = '{"holdings":[' + row + ',{"weight_pct":1,"holding_days":5000,"name":"示例 20,000 ETF 5000 777"}]}'
    file_ = ('{"schema_version":1,"data":{"page":{"holdings":[' + row + ',{"weight_pct":1.0,"holding_days":777,"name":"中证5000"}]},"page_raw":'
             + json.dumps(page) + '}}')
    amounts.assert_absent(page, s, shape=pg)                               # 页面原文：页面在根上
    amounts.assert_absent(file_, s, shape=fl, schema_version=1)            # 比例版文件：页面在 data.page、data.page_raw，根上的 schema_version 等于 1
    for obj, kw in ((page, {}), (page, {"shape": ot}), (page, {"shape": fl, "schema_version": 1}),          # 同一个对象，换一种形状说明就拦
                    (file_, {}), (file_, {"shape": pg}), (file_, {"shape": ot, "schema_version": 1}),
                    (file_, {"shape": fl}), (file_, {"shape": fl, "schema_version": 2}), (file_, {"shape": fl, "schema_version": 0}),   # 版本号要恰好等于
                    ('{"data":{"page":{"holdings":[{"weight_pct":88.8}]}}}', {"shape": pg}),               # 页面原文里没有 data.page 这一层
                    ('{"data":{"page_raw":"{\\"holdings\\":[{\\"holding_days\\":777}]}"}}', {"shape": pg}),
                    ('{"holdings":[{"weight_pct":88.8}]}', {"shape": fl, "schema_version": 1}),            # 比例版文件的根上没有 holdings
                    ('{"kind":"view","holdings":[' + row + ']}', {})):                                     # 事件里出现页面形状的数：拦
        with pytest.raises(amounts.AmountsError):
            amounts.assert_absent(obj, s, **kw)
    with pytest.raises(ValueError, match="shape"):
        amounts.assert_absent(page, s, shape="ratio")
    for v, ver in (("1", 1), ("2", 2)):                                   # schema_version：只有“比例版文件 + 根上 + JSON 整数 + 等于”这一种不比
        sv = _secrets_of("1.00", "2.00")
        amounts.assert_absent('{"schema_version":' + v + '}', sv, shape=fl, schema_version=ver)
    sv = _secrets_of("1.00", "2.00")
    for obj, kw in (('{"schema_version":1}', {"shape": fl, "schema_version": 2}), ('{"schema_version":2}', {"shape": fl, "schema_version": 1}),
                    ('{"schema_version":-1}', {"shape": fl, "schema_version": 1}), ('{"schema_version":1.0}', {"shape": fl, "schema_version": 1}),
                    ('{"schema_version":"1.0"}', {"shape": fl, "schema_version": 1}), ('{"data":{"schema_version":1}}', {"shape": fl, "schema_version": 1}),
                    ('{"schema_version":[1]}', {"shape": fl, "schema_version": 1}), ('{"schema_version":1}', {"shape": pg, "schema_version": 1}),
                    ('{"schema_version":1}', {"schema_version": 1}), ('{"schema_version":1}', {"shape": fl}),
                    (json.dumps({"x": '{"schema_version":1}'}), {"shape": fl, "schema_version": 1}), ('{"schema_version":true,"n":1}', {"shape": fl, "schema_version": 1})):
        with pytest.raises(amounts.AmountsError):
            amounts.assert_absent(obj, sv, **kw)
    # 下面每一条在“页面原文”和“比例版文件”两种说明下都拦：路径不在白名单上，或者超过了上限
    hits = ['{"x":88.8}', '{"data":{"notes":[88.8]}}', '{"data":{"items":[{"n":5000}]}}', '{"days":20000}', '{"n":1}', '{"holding_days":777}',
            json.dumps({"data": {"page_raw": '{"extra":88.8}'}}), json.dumps({"data": {"page_raw": '{"holdings":[{"extra":20000}]}'}}),
            '{"data":{"page":{"holdings":[{"weight":88.8}]}}}', '{"data":{"page":{"weight_pct":88.8}}}', '{"holdings":{"weight_pct":88.8}}',
            '{"holdings":[[{"weight_pct":88.8}]]}', '{"data":{"view":{"holdings":[{"weight_pct":88.8,"holding_days":777}]}}}',
            '{"data":{"holdings":[{"weight_pct":88.8}]}}', '{"page":{"holdings":[{"holding_days":777}]}}',
            '{"holdings":[{"holding_days":36600}]}', '{"holdings":[{"weight_pct":36600.0}]}', '{"holdings":[{"weight_pct":777}]}',      # 白名单路径上超过上限照样比
            '{"data":{"page":{"holdings":[{"holding_days":36600}]}}}', '{"data":{"page":{"holdings":[{"weight_pct":777.0}]}}}',
            '{"holdings":[{"holding_days":88.8}]}', '{"holdings":[{"holding_days":"777.0"}]}',                                   # 持有天数的位置只豁免 JSON 整数
            '{"data":{"page":{"holdings":[{"holding_days":88.8}]}}}',
            '{"schema_version":5000}', '{"data":{"schema_version":1}}', '{"schema_version":1.0}',
            json.dumps({"data": {"notes": ['{"holdings":[{"weight_pct":88.8}]}']}}), json.dumps({"x": '{"schema_version":1}'}),      # JSON 字符串里的路径接着外面往下算
            json.dumps({"data": {"page_raw": '{"data":{"page":{"holdings":[{"holding_days":777}]}}}'}}),
            '{"name":"示例20000"}', '{"data":{"notes":["示例20000"]}}', '{"holdings":[{"action":"示例20000"}]}', '{"holdings":[{"rules":["示例5000"]}]}',
            '{"holdings":[{"name":["示例20000"]}]}', '{"data":{"items":[{"name":"示例20000"}]}}',                              # 名称以外的字符串里的整数照旧比
            '{"data":{"page":{"holdings":[{"action":"示例20000"}]}}}',
            '{"holdings":[{"name":"示例88.8"}]}', '{"holdings":[{"name":"约2万"}]}', '{"holdings":[{"name":"示例20000.0"}]}',     # 名称里带小数点、万的照旧比
            '{"data":{"page":{"holdings":[{"name":"示例88.8"}]}}}',
            '{"holdings":[{"示例20000":"x"}]}']                                                                                 # 行里的键不是名称
    for h in hits:
        for kw in ({"shape": pg}, {"shape": fl, "schema_version": 1}, {}):
            with pytest.raises(amounts.AmountsError):
                amounts.assert_absent(h, s, **kw)
    # 整条路走一遍：名称里的整数、占比、持有天数、schema_version 都和某个金额数值相同，比例版照常发
    rows = [("510300.SH", "中证1000ETF", "坚定持有", [], 1000.0, 1000, 2.0, 2000), ("159001.SZ", "国证2000ETF", "坚定持有", [], 1000.0, 1, 1.0, 50)]
    d = diag_of(rows)
    p = ratio.build_page(d)
    data = amounts.build(d, p, vw.page_bytes(p))
    assert [r["weight_pct"] for r in p["holdings"]] == [50.0, 50.0] and data["total_market_value"] == "2000.00"
    assert [r["cost"] for r in data["holdings"]] == ["2000.00", "1.00"] and data["holdings"][1]["unrealized_pnl"] == "999.00"
    s = amounts.secrets(data, d)
    doc = task.build(p, NOW, with_event=False, guard=s)
    assert doc["schema_version"] == 1 and doc["data"]["page"]["holdings"][0]["holding_days"] == 2000
    for bad in (dict(d, holdings=[dict(d["holdings"][0], name="中证1000.0ETF"), d["holdings"][1]]),      # 同一个数带上小数点：拦
                dict(d, holdings=[dict(d["holdings"][0], action="持有1000"), d["holdings"][1]])):       # 同一个整数出现在名称以外：拦
        with pytest.raises(amounts.AmountsError):
            task.build(ratio.build_page(bad), NOW, with_event=False, guard=s)


def test_c12_task_states_the_shape_of_each_checked_object(monkeypatch):
    """S3-1（W23.4 第 1 条）：任务里的三次调用各说各的形状——页面原文、事件（不说明）、比例版文件（带版本号）。"""
    seen = []
    real = amounts.assert_absent

    def spy(obj, s, **kw):
        seen.append((type(obj).__name__, kw))
        return real(obj, s, **kw)
    monkeypatch.setattr(amounts, "assert_absent", spy)
    monkeypatch.setattr(task.vw, "load_salt", lambda create=False: b"\x07" * 32)
    monkeypatch.setattr(task.vw, "view_chain", lambda: type("C", (), {"append": lambda self, e: None})())
    d = diag_of()
    p = ratio.build_page(d)
    s = amounts.secrets(amounts.build(d, p, vw.page_bytes(p)), d)
    task.build(p, NOW, with_event=True, guard=s)
    assert seen == [("bytes", {"shape": amounts.SHAPE_PAGE}), ("dict", {}),
                    ("bytes", {"shape": amounts.SHAPE_FILE, "schema_version": task.SCHEMA_VERSION})] and task.SCHEMA_VERSION == 1
    # 页面形状的数混进事件：事件那一次没有任何豁免，整次失败（结构断言换成放行的，单看边界断言）
    rows = [("510300.SH", "示例", "坚定持有", [], 1000.0, 1000, 2.0, 12)]
    d = diag_of(rows)
    p = ratio.build_page(d)
    s = amounts.secrets(amounts.build(d, p, vw.page_bytes(p)), d)
    monkeypatch.setattr(task, "check_event", lambda e: e.update(holdings=[{"weight_pct": 100.0, "holding_days": 2000, "name": "示例2000"}]))
    with pytest.raises(amounts.AmountsError):
        task.build(p, NOW, with_event=True, guard=s)


def test_c12_guard_strips_thousands_separators():
    """S2-4（存活变异 N14）：带千分位的写法按数值拦。用例拆开之后的每一段都不等于任何要守的值，所以只有去掉千分位才拦得住。"""
    rows = [("600000.SH", "示例", "坚定持有", [], 4321.07, 1, 1000.0, 3)]
    d = diag_of(rows)
    p, raw = page_and_raw(d)
    data = amounts.build(d, p, raw)
    assert data["holdings"][0] == {"ticker": "600000.SH", "market_value": "4321.07", "cost": "1000.00", "unrealized_pnl": "3321.07"}
    s = amounts.secrets(data, d)
    for piece in ("4", "3", "321.07", "321", "321.1", "07", "4 元 321.07", "4,3,21.07", "4,32107", "43,21.07"):
        amounts.assert_absent({"n": piece}, s)                            # 拆开的每一段、位置不对的分隔符都不是金额
    for h in ("4,321.07", "4 321.07", "4_321.07", "4'321.07", "4 321.07", "４，３２１．０７", "-4,321.07", "市值4,321.07元", "3,321.07",
              "4,321", "4,321.1", "约 3,321 元"):
        with pytest.raises(amounts.AmountsError):
            amounts.assert_absent({"n": h}, s)
    big = _secrets_of("1234567.89")
    amounts.assert_absent({"n": "1 元 234 567.89"}, big)
    for h in ("1,234,567.89", "1 234 567.89", "1,234,568", "１，２３４，５６７．８９"):
        with pytest.raises(amounts.AmountsError):
            amounts.assert_absent({"n": h}, big)


def test_c12_guard_false_positive_rate_on_synthetic_portfolios():
    """W23.1 第 7 条、W23.2：合成组合（代码按真实号段生成）上，边界断言不误伤比例版。完整的 5 万组仿真在仓库外做。"""
    rng = random.Random(2026)
    names = ["浦发银行", "平安银行", "万科A", "贵州茅台", "宁德时代", "中芯国际", "招商银行", "比亚迪",
             "沪深300ETF", "中证500ETF", "中证1000ETF", "国证2000ETF", "科创50ETF", "红利100", "中证A500ETF", "创业板50ETF"]     # 真实 ETF、指数名称的写法（S2-2）
    hits = 0
    for _ in range(300):
        rows, used = [], set()
        for i in range(rng.randint(1, 20)):
            t = rng.choice([f"{rng.randint(1, 3999):06d}.SZ", f"{rng.randint(300001, 301999):06d}.SZ", rng.choice([f"{rng.randint(600000, 601999):06d}.SH", f"{rng.randint(603000, 603999):06d}.SH", f"{rng.randint(605000, 605999):06d}.SH"])])   # D1 29.11：602、604 不是真实号段
            if t in used:
                continue
            used.add(t)
            price, shares = round(rng.uniform(2, 300), 2), rng.randint(1, 500) * 100
            rows.append((t, rng.choice(names), "坚定持有", [], round(price * shares, 2), shares, price / (1 + rng.gauss(0.05, 0.3)) + 0.01, rng.randint(1, 2500)))
        d = diag_of(rows)
        p = ratio.build_page(d)
        s = amounts.secrets(amounts.build(d, p, vw.page_bytes(p)), d)
        try:
            task.build(p, NOW, with_event=False, guard=s)
        except amounts.AmountsError:
            hits += 1
    assert hits == 0


def test_c12_event_shape_is_asserted(world, monkeypatch):
    good = {"kind": "view", "key": f"view:diagnosis_ratio:{AS_OF}:" + "a" * 64, "page": "diagnosis_ratio", "decision_date": AS_OF, "digest": "a" * 64}
    task.check_event(good)
    task.check_event(None)
    for bad in (good | {"total": "1.00"}, {k: v for k, v in good.items() if k != "page"}, good | {"kind": "seen"}, good | {"page": "diagnosis"},
                good | {"digest": "A" * 64}, good | {"digest": "a" * 63}, good | {"decision_date": "20261023"},
                good | {"key": good["key"] + ":88888888.88"}, dict(reversed(list(good.items())))):
        with pytest.raises(amounts.AmountsError):
            task.check_event(bad)
    monkeypatch.setattr(task.vw, "page_digest", lambda salt, body: "Z" * 64)          # 事件形状不对：整次不写
    rc, st = go()
    assert rc == 3 and st["error"] == "AmountsError" and not world["ratio"].exists() and not (world["led"] / "views/chain.jsonl").exists()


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
        amounts.assert_absent('{"x":"8888.88"}', amounts.secrets({"holdings": [], "total_market_value": "8888.88"}))


# ---------------------------------------------------------------------------- 失败、输出、异常、转储
def test_c12_amounts_failure_keeps_the_ratio_view(world):
    rows = [("600000.SH", "浦发银行", "坚定持有", [], 1e14, 1, 5.0, 3)]     # 超上限：金额版 failed，比例版照常
    rc, st = go(diagnose=lambda s, a: diag_of(rows))
    raw = world["amounts"].read_bytes()
    doc = json.loads(raw)
    assert rc == 0 and st["published"] and (st["amounts"], st["amounts_error"]) == ("failed", "AmountsError") and len(raw) == 1024
    assert (doc["status"], doc["data"], doc["reason"]) == ("failed", None, task.AMOUNTS_FAILED)
    assert json.loads(world["ratio"].read_bytes())["data"]["page"]["holdings"][0]["weight_pct"] == 100.0
    assert b"100000000000000" not in raw + (world["u"] / "last_run.json").read_bytes()
    assert go()[1]["amounts"] == "ok"


def test_c12_task_refuses_amounts_when_dumpable(world, monkeypatch):
    """B-1：进程没能关掉内存转储，就不产出金额；比例版照常。"""
    assert go()[1]["amounts"] == "ok"
    monkeypatch.setattr(task, "_harden", lambda: False)
    rc, st = go()
    raw = world["amounts"].read_bytes()
    doc = json.loads(raw)
    assert rc == 0 and st["published"] and (st["amounts"], st["amounts_error"]) == ("failed", "CoreDumpable")
    assert (doc["status"], doc["data"], doc["reason"]) == ("failed", None, task.NODUMP_FAILED) and leaks(raw) == []


def test_c12_raw_values_are_guarded_when_amounts_failed(world, monkeypatch):
    """S2-4（存活变异 N27）：金额版因为进程可转储而 failed 时，诊断结果里的原值照样要守。名称里带着市值原值：整次失败，不写事件、不发布。"""
    monkeypatch.setattr(task, "_harden", lambda: False)
    rows = [("600000.SH", "示例8888.88", "坚定持有", [], 8888.88, 1, 7777.77, 3)]
    assert ratio.build_page(diag_of(rows))["holdings"][0]["name"] == "示例8888.88"       # 比例版自己的检查放过它
    rc, st = go(diagnose=lambda s, a: diag_of(rows))
    assert rc == 3 and st == {"status": "failed", "published": False, "error": "AmountsError"}
    assert not world["ratio"].exists() and not world["amounts"].exists() and not (world["led"] / "views/chain.jsonl").exists()
    rows = [("600000.SH", "示例7777.77", "坚定持有", [], 8888.88, 1, 7777.77, 3)]          # 成本原值（均价 × 股数）同样守
    assert go(diagnose=lambda s, a: diag_of(rows))[0] == 3 and not world["ratio"].exists()
    rows = [("600000.SH", "示例", "坚定持有", [], 8888.88, 1, 7777.77, 3)]                 # 对照：名称里没有金额，比例版照常，金额版 failed
    rc, st = go(diagnose=lambda s, a: diag_of(rows))
    assert rc == 0 and st["published"] and (st["amounts"], st["amounts_error"]) == ("failed", "CoreDumpable") and world["ratio"].exists()
    assert json.loads(world["amounts"].read_bytes())["data"] is None


def test_c12_amounts_decided_before_the_store_is_opened(world, monkeypatch):
    """S2-5（W23.3 第 4 条）：要不要产出金额，在打开持仓库之前就定下。定为不产出之后，不论持仓库在不在，金额版都是 failed。"""
    order = []
    real_open = task._open_store

    def opener():
        order.append("open")
        return real_open()
    monkeypatch.setattr(task, "_harden", lambda: order.append("harden") or False)
    rc, st = go(open_store=opener)
    assert order == ["harden", "open"] and rc == 0 and st["published"] and (st["amounts"], st["amounts_error"]) == ("failed", "CoreDumpable")
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(world["db"].parent / "absent.sqlite"))      # 持仓库不在：比例版 missing，金额版仍然是 failed
    order.clear()
    rc, st = go(open_store=opener)
    raw = world["amounts"].read_bytes()
    doc = json.loads(raw)
    assert order == ["harden", "open"] and rc == 0 and (st["status"], st["amounts"], st["amounts_error"]) == ("missing", "failed", "CoreDumpable")
    assert (doc["status"], doc["data"], doc["reason"], doc["as_of"]) == ("failed", None, task.NODUMP_FAILED, None) and len(raw) == 1024
    monkeypatch.setattr(task, "_harden", lambda: order.append("harden") or True)             # 对照：关掉了转储，持仓库不在时是 missing
    order.clear()
    rc, st = go(open_store=opener)
    assert order == ["harden", "open"] and (st["status"], st["amounts"]) == ("missing", "missing") and "amounts_error" not in st
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_AMOUNTS")                                         # 金额开关没开：不调用 prctl
    order.clear()
    assert go(open_store=opener)[0] == 0 and order == ["open"]


def test_c12_shm_fixtures_removed_when_the_test_process_is_killed(tmp_path):
    """S2-6：测试进程被强杀（SIGKILL，或 pytest 超时用的 os._exit）时，/dev/shm 上登记过的夹具目录由看守进程删掉；正常收尾的也不留。"""
    import signal
    import time
    code = ("import os, signal, sys\nsys.path.insert(0, sys.argv[1])\nimport shm_guard\n"
            "d = shm_guard.mkdtemp('qm-c12-killed-')\n(d / 'sub').mkdir()\n(d / 'sub/holdings_amounts.json').write_text('88888888.88')\n"
            "keep = shm_guard.mkdtemp('qm-c12-released-')\nshm_guard.release(keep)\n"
            "print(d, keep, flush=True)\n"
            "if sys.argv[2] == 'kill':\n    os.kill(os.getpid(), signal.SIGKILL)\n"
            "if sys.argv[2] == 'exit':\n    os._exit(1)\n"                                    # pytest 超时（thread 方式）就是这样退出的
            "if sys.argv[2] == 'group':\n    os.killpg(0, signal.SIGKILL)\n"                  # 整个进程组一起杀：看守进程在自己的会话里，不在组里
            "if sys.argv[2] == 'sig':\n"                                                      # 看守进程自己先收到 TERM、INT、HUP：它不理会
            "    import time\n    time.sleep(1)\n"                                              # 等看守进程起来（它启动后第一件事是忽略这些信号）
            "    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):\n        os.kill(shm_guard._state['proc'].pid, s)\n"
            "    time.sleep(0.5)\n    os.kill(os.getpid(), signal.SIGKILL)\n"
            "raise SystemExit(0)\n")
    for how, want in (("kill", -signal.SIGKILL), ("exit", 1), ("group", -signal.SIGKILL), ("sig", -signal.SIGKILL), ("normal", 0)):
        r = subprocess.run([sys.executable, "-c", code, str(Path(__file__).parent), how], capture_output=True, text=True, cwd=tmp_path, timeout=30,
                           start_new_session=True)
        d, keep = (Path(x) for x in r.stdout.split())
        try:
            assert r.returncode == want and str(d).startswith("/dev/shm/qm-c12-killed-") and not keep.exists(), (how, r.returncode, r.stderr[-300:])
            deadline = time.monotonic() + 10
            while d.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not d.exists(), how                                    # 带合成金额的夹具目录没有留下
        finally:
            if str(d).startswith("/dev/shm/qm-c12-killed-"):             # 这条测试自己失败时也不留东西
                shutil.rmtree(d, ignore_errors=True)


def test_c12_shm_fixtures_are_swept_at_session_start(tmp_path):
    """S3-4（W23.4 第 4 条）：名字里的进程已经不在的夹具目录，在测试会话开始时删掉；进程还活着的、名字不符合格式的不动。"""
    import shm_guard
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    root = tmp_path / "shm"
    root.mkdir()
    names = {"dead": f"qm-b5-gw-p{gone.pid}-abc_1234", "dead2": f"qm-c12-other-p{gone.pid}-zz9", "alive": f"qm-b5-test-p{os.getpid()}-abc_1234",
             "init": "qm-b5-test-p1-abcd", "nopid": "qm-b5-gw-abcd1234", "other": f"xx-b5-p{gone.pid}-abcd", "upper": f"qm-b5-P{gone.pid}-abcd",
             "tail": f"qm-b5-p{gone.pid}-", "file": f"qm-b5-gw-p{gone.pid}-afile"}
    for k, n in names.items():
        if k == "file":
            (root / n).write_text("x")
        else:
            (root / n / "users/u01").mkdir(parents=True)
            (root / n / "users/u01/holdings_amounts.json").write_text("88888888.88")
    assert shm_guard.sweep(str(root)) == sorted([names["dead"], names["dead2"]])
    assert sorted(x.name for x in root.iterdir()) == sorted(n for k, n in names.items() if k not in ("dead", "dead2"))
    assert shm_guard.sweep(str(root)) == [] and shm_guard.sweep(str(tmp_path / "absent")) == []
    d = shm_guard.mkdtemp("qm-c12-named-")                                 # 夹具建出来的名字带着本进程的进程号，符合清扫认的格式
    try:
        m = shm_guard.NAME.match(d.name)
        assert m and int(m.group(1)) == os.getpid() and d.name.startswith(f"qm-c12-named-p{os.getpid()}-")
        assert shm_guard.sweep() == [] or d.exists()                       # 自己的进程还活着：不删
        assert d.exists()
    finally:
        shm_guard.release(d)
    # 真的会话开始：/dev/shm 上留一个“上次被强杀”的目录，起一次 pytest（只收集），它被清掉
    stale = Path(f"/dev/shm/qm-c12-stale-p{gone.pid}-t1")
    live = Path(f"/dev/shm/qm-c12-stale-p{os.getpid()}-t2")
    try:
        for x in (stale, live):
            x.mkdir()
            (x / "f").write_text("88888888.88")
        r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "--no-cov", "tests/v2/test_mobile_deploy.py"],
                           cwd=REPO, capture_output=True, text=True, timeout=50, env=os.environ | {"PYTHONDONTWRITEBYTECODE": "1"})
        assert r.returncode == 0 and not stale.exists() and live.exists(), (r.stdout[-300:], r.stderr[-300:])
        stale.mkdir()                                                      # 看守进程起来时（第一次建夹具）也清扫一次：不经过 conftest 的用法
        r = subprocess.run([sys.executable, "-c", "import sys\nsys.path.insert(0, sys.argv[1])\nimport shm_guard\n"
                            "shm_guard.release(shm_guard.mkdtemp('qm-c12-first-'))\n", str(Path(__file__).parent)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0 and not stale.exists() and live.exists(), r.stderr[-300:]
    finally:
        for x in (stale, live):
            shutil.rmtree(x, ignore_errors=True)


def test_c12_shm_sweep_leaves_directories_owned_by_someone_else(tmp_path, monkeypatch):
    """S5-1（W23.5）：名字符合格式、名字里的进程已经不在，但属主不是自己的目录，清扫不删。

    测试进程不是 root，造不出真正属于别人的目录，所以用两种替身：lstat 对其中一个目录报别人的 st_uid；getuid 报别的值。都建在临时目录里。"""
    import shm_guard
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    root = tmp_path / "shm"
    root.mkdir()
    mine, theirs = f"qm-c12-own-p{gone.pid}-abc_1", f"qm-c12-own-p{gone.pid}-abc_2"

    def make(*names):
        for n in names:
            (root / n / "users/u01").mkdir(parents=True, exist_ok=True)
            (root / n / "users/u01/holdings_amounts.json").write_text("88888888.88")
    make(mine, theirs)
    uid, real_lstat, real_getuid = os.getuid(), os.lstat, os.getuid
    asked = []

    def lstat(p, *a, **k):                                                 # 只有 theirs 这一个目录本身“属于别人”，其余原样
        st = real_lstat(p, *a, **k)
        if os.fspath(p) == str(root / theirs):
            asked.append(theirs)
            return os.stat_result(tuple(st[:4]) + (uid + 1,) + tuple(st[5:10]))
        return st
    with monkeypatch.context() as m:
        m.setattr(shm_guard.os, "lstat", lstat)
        assert shm_guard.sweep(str(root)) == [mine]                        # 同一次清扫：自己的删掉，别人的留下
        assert asked and sorted(x.name for x in root.iterdir()) == [theirs]
        assert (root / theirs / "users/u01/holdings_amounts.json").read_text() == "88888888.88"
        assert shm_guard.sweep(str(root)) == [] and (root / theirs).is_dir()
    make(mine)
    with monkeypatch.context() as m:                                       # Judge 探针的做法：本进程“变成”别的用户，两个目录都不是它的
        m.setattr(shm_guard.os, "getuid", lambda: real_getuid() + 12345)
        assert shm_guard.sweep(str(root)) == []
        assert sorted(x.name for x in root.iterdir()) == [mine, theirs]
    assert os.lstat is real_lstat and os.getuid is real_getuid             # 替身已经撤掉
    assert shm_guard.sweep(str(root)) == [mine, theirs] and list(root.iterdir()) == []      # 前面没删只是因为属主，不是名字或进程号


def test_c12_nodump_is_one_implementation():
    """R-1（W23.4 第 5 条）：quantmind/v2/nodump.py 只是转发；网关和任务用的就是 quantmind/common/nodump.py 里的那两个函数。"""
    from quantmind.common import nodump as common
    from quantmind.v2 import nodump as v2
    from quantmind.v2.mobile_gw import __main__ as gmain
    from quantmind.v2.mobile_gw import app as gwapp
    assert v2.disable is common.disable and v2.is_off is common.is_off and (v2.PR_GET_DUMPABLE, v2.PR_SET_DUMPABLE) == (3, 4)
    src = (REPO / "quantmind/v2/nodump.py").read_text(encoding="utf-8")
    assert "def " not in src and "ctypes" not in src and "harden" not in [x.strip() for x in v2.__all__]
    assert gwapp.core_dumps_off is common.is_off                         # 网关的金额路由每次核对的就是这一个
    assert "nodump.disable" in (REPO / "quantmind/v2/mobile_gw/__main__.py").read_text(encoding="utf-8") and callable(gmain.harden)
    assert "_harden = nodump.disable" in (REPO / "quantmind/v2/mobile_holdings/task.py").read_text(encoding="utf-8")
    csrc = (REPO / "quantmind/common/nodump.py").read_text(encoding="utf-8")
    assert [x for x in csrc.splitlines() if x.startswith(("import ", "from "))] == ["from __future__ import annotations", "import ctypes", "import logging", "import os"]


def test_c12_entry_points_turn_core_dumps_off(tmp_path):
    """B-1：两个命令行入口真的调用了 prctl。子进程里跑入口，之后 PR_GET_DUMPABLE 是 0，/proc/self/status 的属主变成 root。

    /proc/self/status 里没有“dumpable”这一项（只有 CoreDumping），所以用 prctl(PR_GET_DUMPABLE) 和属主来确认。
    不在测试里让进程真的崩溃：那会往 Windows 的 %TEMP%\\wsl-crashes 写文件。
    """
    (tmp_path / "home").mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1",
           "QM_MOBILE_GW_STATE": str(tmp_path / "gwstate")}
    probe = ("import ctypes, os, sys\nfrom quantmind.v2.{mod} import __main__ as m\nrc = m.main({argv})\n"
             "print('RESULT', rc, ctypes.CDLL(None).prctl(3, 0, 0, 0, 0), os.stat('/proc/self/status').st_uid, flush=True)\n")
    before = ("import ctypes, os\nprint('RESULT', ctypes.CDLL(None).prctl(3, 0, 0, 0, 0), os.stat('/proc/self/status').st_uid)\n")
    r = subprocess.run([sys.executable, "-c", before], env=env, capture_output=True, text=True, cwd=tmp_path)
    assert r.stdout.split()[1:] == ["1", str(os.getuid())]               # 对照：普通进程可转储
    for mod, argv in (("mobile_holdings", ["run"]), ("mobile_gw", ["devices"])):
        r = subprocess.run([sys.executable, "-c", probe.format(mod=mod, argv=argv)], env=env, capture_output=True, text=True, cwd=tmp_path)
        line = next(x for x in r.stdout.splitlines() if x.startswith("RESULT"))
        assert line.split()[1:] == ["0", "0", "0"], (mod, r.stdout, r.stderr[-300:])
    from quantmind.v2 import nodump
    r = subprocess.run([sys.executable, "-c", "from quantmind.v2 import nodump\nprint(nodump.is_off(), nodump.disable(), nodump.is_off())"],
                       env=env, capture_output=True, text=True, cwd=tmp_path)
    assert r.stdout.split() == ["False", "True", "True"] and nodump.PR_SET_DUMPABLE == 4


def test_c12_task_output_and_errors_carry_no_amounts(world, capsys, monkeypatch):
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
        for p in list((REPO / rel).glob("*.py")) + [REPO / "quantmind/v2/nodump.py"]:
            imports = [x for x in p.read_text(encoding="utf-8").splitlines() if x.lstrip().startswith(("import ", "from "))]
            assert not [x for x in imports if any(n in x for n in NET)], p.name          # 不联网：没有能把金额推出去的东西
    import inspect

    from quantmind.v2.mobile_gw import app as gwapp
    names = set(re.findall(r'"(me/[a-z_/]+|owner/[a-z_/]+|sync/[a-z_/]+|assistant/[a-z_/]+|pair)", self\.h_', inspect.getsource(gwapp.Gateway.__init__)))
    assert names == {"pair", "sync/latest", "sync/g/index", "sync/g/file", "me/seen", "me/actions", "me/chain/head", "me/holdings_ratio",
                     "me/holdings_amounts", "me/holdings_actions", "me/review_attribution",
                     "owner/devices/revoke", "assistant/ask"}      # 没有推送、通知一类的路由（C13 加了持仓行为、C14 加了复盘归因的只读路由；C17 加了问证据，D1 事后改动 34）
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
