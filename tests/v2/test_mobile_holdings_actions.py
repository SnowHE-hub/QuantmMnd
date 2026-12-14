"""C13 持仓行为确认（预登记 docs/v2/prereg/C13_holdings_actions.md；D1 事后改动 30）.

持仓库是夹具里现造的假库（临时目录），股数、价格、费用、本金、账户名都是认得出的金丝雀。产物写在 /dev/shm 下的
临时目录，账本写在 tmp_path。沿用导出测试的文件审计钩子：每个测试结束都确认没有打开、列出或创建过真实的个人目录。

假库（决策日 d = 2026-10-23，d-1 = 2026-10-22）：
- 600000.SH：10-12 买 31400，之后没动                      → 未动（只计数）
- 300750.SZ：10-12 买 9300，10-23 卖 4100                 → 卖出（减仓）
- 830799.BJ：10-12 买 1700，10-23 全部卖出                 → 卖出（清仓）
- 688981.SH：10-23 新买 2300                               → 买入（新建）
"""
from __future__ import annotations

import json
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest
import shm_guard
from test_decision_users import rewrite
from test_mobile_export import _touched
from test_mobile_holdings import leaked

from quantmind.v2.decision_ledger import users as us
from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.privacy import PrivacyError
from quantmind.v2.decision_ledger.timing import Calendar
from quantmind.v2.holdings.store import HoldingsStore
from quantmind.v2.mobile_holdings import actions, task
from quantmind.v2.mobile_holdings.store_ro import ReadOnlyStore

AS_OF, PREV = "2026-10-23", "2026-10-22"
NOW = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
ACCOUNT = "金丝雀账户甲"
CANARY = ["31400", "9300", "4100", "2300", "1700", "27.1828", "26.93", "987654", "7.77", ACCOUNT, "金丝雀", "买入逻辑原文"]
DAYS = [str(d.date()) for d in pd.bdate_range("2026-10-01", "2027-04-30")]
EXPECT = [("300750.SZ", "卖出"), ("688981.SH", "买入"), ("830799.BJ", "卖出")]
BASIS = f"持仓库 {PREV} → {AS_OF} 的股数变化方向"
ENVS = ("QM_MOBILE_HOLDINGS", "QM_MOBILE_HOLDINGS_DIR", "QM_MOBILE_HOLDINGS_ACCOUNT", "QM_MOBILE_HOLDINGS_AMOUNTS", "QM_MOBILE_HOLDINGS_ACTIONS",
        "QM_DECISION_VIEW_LOG", "QM_V2_HOLDINGS_DB", "QM_DECISION_USER_CHAIN")


@pytest.fixture(autouse=True)
def no_personal_dir(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)
    _touched.clear()
    yield
    assert _touched == []


@pytest.fixture
def shm():
    d = shm_guard.mkdtemp("qm-c13-test-")                               # 测试进程被强杀也会删掉（S2-6）
    yield d
    shm_guard.release(d)


def lot(st, t, d, n):
    st.add_lot(ACCOUNT, ticker=t, buy_date=d, shares=n, price=27.1828, fees=7.77, rationale="买入逻辑原文", note="金丝雀备注")


def sell(st, t, d, n):
    st.add_transaction(ACCOUNT, type="sell", ticker=t, trade_date=d, shares=n, price=26.93, fees=7.77, note="金丝雀卖出")


def make_db(path: Path, ref, build) -> Path:
    st = HoldingsStore(path, refdata=ref)
    st.create_account(ACCOUNT, "均衡", capital=987654.32)
    build(st)
    return path


def base(st):
    lot(st, "600000.SH", "2026-10-12", 31400)
    lot(st, "300750.SZ", "2026-10-12", 9300)
    lot(st, "830799.BJ", "2026-10-12", 1700)
    sell(st, "300750.SZ", AS_OF, 4100)
    sell(st, "830799.BJ", AS_OF, 1700)
    lot(st, "688981.SH", AS_OF, 2300)


@pytest.fixture
def ref(make_ref):
    return make_ref()


@pytest.fixture
def db(tmp_path, ref):
    return make_db(tmp_path / "fake_store/holdings.sqlite", ref, base)


@pytest.fixture
def world(tmp_path, shm, db, monkeypatch):
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm / "out"))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    monkeypatch.setenv("QM_MOBILE_HOLDINGS", "1")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_ACTIONS", "1")
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    u = shm / "out/users/u01"
    return {"out": shm / "out", "led": tmp_path / "led", "db": db, "dir": u, "file": u / "actions.json", "ratio": u / "holdings_ratio.json"}


def diagnose(store, account):
    """假的诊断：比例版只要一行；结果里带着不该出去的金额、股数。"""
    return {"as_of": AS_OF, "holdings": [{"ticker": "600000.SH", "name": "浦发银行", "action": "坚定持有",
                                          "position": {"market_value": 853492.57, "shares": 31400, "holding_days": 9}}]}


def go(db, ref, **kw):
    opener = kw.pop("open_store", None) or (lambda: ReadOnlyStore(db, refdata=ref))
    return task.run(clock=lambda: NOW, diagnose=kw.pop("diagnose", diagnose), open_store=opener, **kw)


def doc(w) -> dict:
    return json.loads(w["file"].read_bytes())


def ro(db, ref):
    return ReadOnlyStore(db, refdata=ref)


# ---------------------------------------------------------------------------- 1. 推出规则
def test_derive_new_add_reduce_clear_and_unchanged(world, db, ref):
    rc, st = go(db, ref)
    assert rc == 0 and st["status"] == "ok" and st["actions"] == "ok" and "actions_error" not in st
    d = doc(world)
    assert d["status"] == "ok" and d["reason"] is None and d["as_of"] == AS_OF and d["source"] == "站长持仓的一次性任务（持仓行为，act-1）"
    page = d["data"]["page"]
    assert [(r["ticker"], r["action"]) for r in page["actions"]] == EXPECT
    assert page["unchanged"] == 1 and page["prev_date"] == PREV and page["format"] == "act-1"
    assert [r["name"] for r in page["actions"]] == ["宁德时代", "中芯国际", "北交样本"]
    assert all(r["decision_date"] == AS_OF and r["basis"] == BASIS for r in page["actions"])


def test_add_counts_as_buy(tmp_path, ref):
    p = make_db(tmp_path / "s.sqlite", ref, lambda st: (lot(st, "600000.SH", "2026-10-12", 31400), lot(st, "600000.SH", AS_OF, 2300)))
    page = actions.build_page(ro(p, ref), ACCOUNT, AS_OF)
    assert [(r["ticker"], r["action"]) for r in page["actions"]] == [("600000.SH", "买入")] and page["unchanged"] == 0


def test_corporate_actions_alone_are_unchanged_but_a_trade_on_the_same_day_still_counts(tmp_path, make_ref):
    dv = pd.DataFrame({"ts_code": ["600000.SH", "688981.SH"], "ex_date": pd.to_datetime([AS_OF, AS_OF]), "cash_div_tax": [0.5, 0.0],
                       "stk_div": [0.3, 0.4], "evidence_id": ["x:1", "x:2"]})
    r = make_ref(dv)

    def build(st):
        lot(st, "600000.SH", "2026-10-12", 31400)                         # 数据湖的送转：股数变多，没有交易
        lot(st, "300750.SZ", "2026-10-12", 9300)
        st.add_transaction(ACCOUNT, type="adjust", ticker="300750.SZ", trade_date=AS_OF, shares=2300, note="手记送转")      # 手记的 adjust
        lot(st, "688981.SH", "2026-10-12", 1700)
        sell(st, "688981.SH", AS_OF, 400)                                 # 同一天既有送转又有卖出：卖出
    p = make_db(tmp_path / "s.sqlite", r, build)
    page = actions.build_page(ro(p, r), ACCOUNT, AS_OF)
    assert [(x["ticker"], x["action"]) for x in page["actions"]] == [("688981.SH", "卖出")] and page["unchanged"] == 2


def test_direction_and_later_trades_do_not_count(ref):
    assert actions.direction(0, 0, 0) is None and actions.direction(0, 100, 0) == "买入" and actions.direction(100, 0, 0) == "卖出"
    assert actions.direction(100, 130, 30) == "未动" and actions.direction(100, 130, 0) == "买入" and actions.direction(100, 100, 0) == "未动"
    assert actions.direction(100, 120, 30) == "卖出"                     # 送转 30，股数只多了 20：卖掉了 10
    tx = {"600000.SH": [{"id": 1, "type": "buy", "ticker": "600000.SH", "trade_date": "2026-10-12", "price": 10.0, "shares": 500.0, "fees": 0.0,
                         "lot_id": 1},
                        {"id": 2, "type": "sell", "ticker": "600000.SH", "trade_date": "2026-10-26", "price": 10.0, "shares": 500.0, "fees": 0.0,
                         "lot_id": None}]}
    assert actions.derive(tx, ref, AS_OF, PREV) == [("600000.SH", "未动")]


# ---------------------------------------------------------------------------- 2、3. 状态
def test_no_prev_when_all_trades_are_on_the_decision_day(world, tmp_path, ref):
    p = make_db(tmp_path / "s.sqlite", ref, lambda st: lot(st, "600000.SH", AS_OF, 2300))
    rc, st = go(p, ref)
    d = doc(world)
    assert rc == 0 and st["actions"] == "no_prev" and d["status"] == "no_prev" and d["data"] is None
    assert d["reason"] == "还没有前一天的持仓，明天开始自动推出" and d["as_of"] == AS_OF
    assert [r["page"] for r in vw.view_chain().read()] == ["diagnosis_ratio"]


def test_no_prev_when_the_calendar_has_no_previous_day(db, ref, monkeypatch):
    store = ro(db, ref)
    monkeypatch.setattr(store.ref, "prev_trading_day", lambda d, inclusive=True: None)
    with pytest.raises(actions.NoPrevDayError):
        actions.build_page(store, ACCOUNT, AS_OF)


def test_missing_store_and_switch_off(world, db, ref, monkeypatch):
    rc, st = go(db, ref, open_store=lambda: None)
    assert rc == 0 and st["actions"] == "missing" and doc(world)["status"] == "missing" and doc(world)["data"] is None
    go(db, ref)
    assert world["file"].exists()
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_ACTIONS")                    # 关掉：上一次的 actions.json 被删，其余与 C13 之前相同
    rc, st = go(db, ref)
    assert rc == 0 and "actions" not in st and not world["file"].exists()
    assert sorted(p.name for p in world["dir"].iterdir()) == ["holdings_ratio.json", "last_run.json"]
    assert json.loads(world["ratio"].read_bytes())["status"] == "ok"


def test_switch_off_writes_nothing_new(world, db, ref, monkeypatch):
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_ACTIONS", "0")
    rc, st = go(db, ref)
    assert rc == 0 and "actions" not in st and not world["file"].exists()
    assert [r["page"] for r in vw.view_chain().read()] == ["diagnosis_ratio"]


def test_failure_is_isolated_and_keeps_only_the_exception_type(world, db, ref, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("31400 股 金丝雀账户甲")
    monkeypatch.setattr(actions, "build_page", boom)
    rc, st = go(db, ref)
    d = doc(world)
    assert rc == 0 and st["status"] == "ok" and st["actions"] == "failed" and st["actions_error"] == "RuntimeError"
    assert d["status"] == "failed" and d["data"] is None and "比例版照常" in d["reason"]
    assert json.loads(world["ratio"].read_bytes())["status"] == "ok"
    blob = world["file"].read_bytes() + (world["dir"] / "last_run.json").read_bytes() + json.dumps(st, ensure_ascii=False).encode()
    assert not any(leaked(c, blob) for c in CANARY)


# ---------------------------------------------------------------------------- 4. 白名单
def test_page_whitelist_is_exact():
    good = {"as_of": AS_OF, "prev_date": PREV, "format": "act-1", "unchanged": 0,
            "actions": [{"ticker": "300750.SZ", "name": "宁德时代", "action": "卖出", "decision_date": AS_OF, "basis": BASIS}]}
    good = {k: good[k] for k in actions.PAGE_KEYS}
    actions.check_page(good)

    def bad(f):
        p = json.loads(json.dumps(good))
        f(p)
        with pytest.raises(actions.ActionsError):
            actions.check_page(p)
    bad(lambda p: p.update(shares=1))
    bad(lambda p: p["actions"][0].update(shares=4100))
    bad(lambda p: p["actions"][0].update(action="未动"))
    bad(lambda p: p["actions"][0].update(action="加仓"))
    bad(lambda p: p["actions"][0].update(basis="持仓库变化"))
    bad(lambda p: p["actions"][0].update(decision_date=PREV))
    bad(lambda p: p["actions"][0].update(ticker="300750"))
    bad(lambda p: p["actions"][0].update(name="成本 30万元"))             # 过账本的隐私闸
    bad(lambda p: p.update(unchanged=-1))
    bad(lambda p: p.update(unchanged=True))
    bad(lambda p: p.update(prev_date=AS_OF))
    bad(lambda p: p.update(format="act-2"))
    bad(lambda p: p["actions"].append(dict(p["actions"][0])))            # 代码重复
    bad(lambda p: p["actions"].append(dict(p["actions"][0], ticker="000004.SZ")))      # 没有按代码排序
    bad(lambda p: p.pop("unchanged"))


# ---------------------------------------------------------------------------- 5. 金丝雀
def test_no_shares_amounts_cost_or_magnitude_anywhere(world, db, ref):
    rc, st = go(db, ref)
    d = doc(world)
    page = d["data"]["page"]
    assert set(page) == set(actions.PAGE_KEYS) and all(set(r) == set(actions.ROW_KEYS) for r in page["actions"])
    rest = re.sub(r"\d{4}-\d{2}-\d{2}|\d{6}\.(SH|SZ|BJ)", "", d["data"]["page_raw"])
    assert sorted(re.findall(r"\d+(?:\.\d+)?", rest)) == ["1", "1"]                 # act-1 的 1，和未动的只数 1
    for w in ("成本", "金额", "市值", "价格", "本金", "新建", "加仓", "清仓", "减仓", "shares", "price", "cost", "amount", "weight"):
        assert w not in d["data"]["page_raw"], w
    out = b"".join(p.read_bytes() for root in (world["out"], world["led"]) for p in sorted(root.rglob("*")) if p.is_file() and p.name != ".salt")
    out += json.dumps(st, ensure_ascii=False).encode()
    for c in CANARY:
        assert not leaked(c, out), c


def test_amounts_guard_runs_on_the_event_when_amounts_are_on(world, db, ref, monkeypatch):
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_AMOUNTS", "1")
    monkeypatch.setattr(task, "_harden", lambda: True)
    seen = []
    real = task.amounts.assert_absent
    monkeypatch.setattr(task.amounts, "assert_absent", lambda obj, s, **k: (seen.append(obj), real(obj, s, **k))[1])
    rc, st = go(db, ref)
    assert rc == 0 and st["actions"] == "ok" and st["amounts"] == "ok"
    assert any(isinstance(x, dict) and x.get("page") == "holdings_actions" for x in seen)


# ---------------------------------------------------------------------------- 6、7. 事件
def test_view_event_digest_and_row_ids(world, db, ref):
    go(db, ref)
    d = doc(world)["data"]
    rows = vw.view_chain().read()
    assert [r["page"] for r in rows] == ["diagnosis_ratio", "holdings_actions"]
    ev = rows[1]
    assert {k: ev[k] for k in task.EVENT_KEYS} == {"kind": "view", "key": f"view:holdings_actions:{AS_OF}:{d['view']['digest']}", "page": "holdings_actions",
                                                    "decision_date": AS_OF, "digest": d["view"]["digest"]}
    assert d["view"] == {"page": "holdings_actions", "decision_date": AS_OF, "digest": ev["digest"]} and d["recordable"] is True
    assert vw.check_page(rows, json.loads(d["page_raw"]))["matches"][0]["page"] == "holdings_actions"
    assert json.loads(d["page_raw"]) == d["page"]
    salt, body = vw.load_salt(), d["page_raw"].encode()
    assert [x["ticker"] for x in d["items"]] == [t for t, _ in EXPECT]
    for x, (t, a) in zip(d["items"], EXPECT, strict=True):
        assert x["decision_item_id"] == vw.row_id(salt, ev["digest"], body, t, a) and x["decision_item_id"].startswith(f"pv:{ev['digest'][:16]}:")
    go(db, ref)                                                             # 同一版只记一次
    assert len(vw.view_chain().read()) == 2


def test_no_event_without_trades_or_without_the_view_switch(world, tmp_path, ref, monkeypatch):
    p = make_db(tmp_path / "s.sqlite", ref, lambda st: lot(st, "600000.SH", "2026-10-12", 31400))
    go(p, ref)
    d = doc(world)["data"]
    assert d["page"]["actions"] == [] and d["page"]["unchanged"] == 1 and d["view"] is None and d["items"] == [] and d["notes"] == ["昨天没有买卖"]
    assert [r["page"] for r in vw.view_chain().read()] == ["diagnosis_ratio"]
    monkeypatch.delenv("QM_DECISION_VIEW_LOG")
    go(make_db(tmp_path / "s2.sqlite", ref, base), ref)
    d = doc(world)["data"]
    assert d["recordable"] is False and d["view"] is None and d["items"] == [] and "不能记录" in d["notes"][0] and len(d["page"]["actions"]) == 3


# ---------------------------------------------------------------------------- 9. 账本
@pytest.fixture
def led(world, db, ref):
    """任务真的跑一遍：views 链里有一条 diagnosis_ratio、一条 holdings_actions。"""
    go(db, ref)
    d = doc(world)["data"]
    ratio = json.loads(world["ratio"].read_bytes())["data"]
    return {"root": world["led"], "act": d, "ratio": ratio, "cal": Calendar(DAYS)}


def act(led, item=None, ref_digest=None, **kw):
    root = led["root"]
    args = {"idem": secrets.token_hex(16), "item_id": item or led["act"]["items"][1]["decision_item_id"],
            "view_ref": {"ref_kind": "view", "ref": (ref_digest or led["act"]["view"]["digest"])[:16]}, "did": "确认", "client": "a1.0.0",
            "act_type": "实际执行", "derived": "由持仓变化推出"} | kw
    return us.write_action(root, "u01", led["cal"], main_rows=Chain(root).read(), view_rows=vw.view_chain(root).read(), **args)


def uverify(led):
    root = led["root"]
    return us.verify_user(root, "u01", led["cal"], main_rows=Chain(root).read(), view_rows=vw.view_chain(root).read())


def test_ledger_records_actual_execution(led):
    recs, replay = act(led, note="调仓换成另一只")
    r = recs[0]
    assert not replay and r["act_type"] == "实际执行" and r["derived"] == "由持仓变化推出" and r["did"] == "确认" and r["decision_date"] == AS_OF
    assert r["fraction"] is None and r["falsify"] is None and r["falsify_code"] is None and r["confidence"] is None and r["note"] == "调仓换成另一只"
    recs, _ = act(led, item=led["act"]["items"][0]["decision_item_id"], did="不是我做的")
    assert recs[0]["did"] == "不是我做的"
    assert uverify(led)["ok"], uverify(led)


@pytest.mark.parametrize("over, code", [
    ({"act_type": None, "derived": None}, "format"),                       # 确认 只在带 act_type 的动作里合法
    ({"act_type": None, "derived": None, "did": "照做"}, "actual"),         # holdings_actions 的条目必须带 act_type
    ({"did": "照做"}, "actual"),
    ({"act_type": "建议执行"}, "actual"),
    ({"derived": None}, "actual"),
    ({"confidence": "高"}, "actual"),
    ({"falsify_code": "below_ma20"}, "actual"),
    ({"did": "部分照做", "fraction": 0.5}, "actual"),
])
def test_ledger_refuses_bad_actual_actions(led, over, code):
    with pytest.raises(us.RefusedError) as e:
        act(led, **over)
    assert e.value.code == code
    assert not us.user_chain(led["root"], "u01").path.exists() or us.user_chain(led["root"], "u01").read() == []


def test_reason_text_with_amounts_is_refused(led):
    for note in ("成本 30万元", "卖了 4100 股", "仓位 50 万"):
        with pytest.raises((PrivacyError, us.RefusedError)):
            act(led, note=note)
    assert not us.user_chain(led["root"], "u01").path.exists() or us.user_chain(led["root"], "u01").read() == []


def test_act_type_only_on_holdings_actions_rows(led):
    pv = led["ratio"]["items"][0]["decision_item_id"]
    with pytest.raises(us.RefusedError) as e:
        act(led, item=pv, ref_digest=led["ratio"]["view"]["digest"])
    assert e.value.code == "actual"
    recs, _ = act(led, item=pv, ref_digest=led["ratio"]["view"]["digest"], act_type=None, derived=None, did="照做")
    assert "act_type" not in recs[0] and "derived" not in recs[0]          # 不带时事件里没有这两个键，与以前逐字节相同
    assert uverify(led)["ok"]


def test_verify_catches_rehashed_tampering(led):
    act(led)
    pv = led["ratio"]["items"][0]["decision_item_id"]
    act(led, item=pv, ref_digest=led["ratio"]["view"]["digest"], act_type=None, derived=None, did="照做")
    ch = us.user_chain(led["root"], "u01")
    rows = ch.read()
    assert uverify(led)["ok"]
    for i, f in ((0, lambda r: r.pop("act_type")), (0, lambda r: r.update(did="照做")), (1, lambda r: r.update(act_type="实际执行", derived="由持仓变化推出")),
                 (0, lambda r: r.update(confidence="高"))):
        bad = [dict(r) for r in rows]
        f(bad[i])
        rewrite(ch, bad)
        res = uverify(led)
        assert not res["ok"] and any("持仓行为" in x or "实际执行" in x or "did" in x for x in res["errors"]), res
    rewrite(ch, rows)
    assert uverify(led)["ok"]


def test_cli_without_view_ref_cannot_record_holdings_actions(led):
    with pytest.raises(us.RefusedError):
        act(led, view_ref=None, act_type=None, derived=None, did="照做")


# ---------------------------------------------------------------------------- 10. 网关
def _gw(tmp_path, shm, **cfg):
    from test_mobile_gateway import Env
    return Env(tmp_path, holdings_dir=shm, **cfg)


def test_gateway_route_serves_actions_to_the_owner_only(tmp_path, shm):
    e = _gw(tmp_path, shm)
    url = "/m/v1/me/holdings_actions.json"
    r = e.call("GET", url)
    assert r.status == 200 and r.json["status"] == "missing" and "持仓行为" in r.json["reason"]
    d = shm / "users/u01"
    d.mkdir(parents=True)
    body = '{"status":"ok","data":{"page_raw":"{}"},"x":"原样  "}'.encode()
    (d / "actions.json").write_bytes(body)
    (d / "actions.json").chmod(0o600)
    r = e.call("GET", url)
    assert r.status == 200 and r.body == body and r.headers["Cache-Control"] == "no-store"
    member, reader = e.add_user("u02", False), e.add_user("u03", True)
    for dev in (member, reader):
        assert e.call("GET", url, None, dev).status == 403
    assert e.call("POST", url, {}).status == 404 and e.call("GET", url, dev=None).status == 401
    (d / "actions.json").chmod(0o644)
    assert e.call("GET", url).json["status"] == "missing"


def _task_into(e, shm, db, ref, monkeypatch):
    monkeypatch.setenv("QM_MOBILE_HOLDINGS", "1")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_ACTIONS", "1")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm))
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(e.world.ledger_dir))
    rc, st = go(db, ref)
    assert rc == 0 and st["actions"] == "ok"
    r = e.call("GET", "/m/v1/me/holdings_actions.json")
    assert r.status == 200 and r.body == (shm / "users/u01/actions.json").read_bytes()
    for c in CANARY:
        assert not leaked(c, r.body), c
    return json.loads(r.body)["data"]


def test_gateway_w_mode_records_actual_execution(tmp_path, shm, db, ref, monkeypatch):
    e = _gw(tmp_path, shm, user_chain=True)
    d = _task_into(e, shm, db, ref, monkeypatch)
    body = {"idem": secrets.token_hex(16), "item_id": d["items"][0]["decision_item_id"], "view_ref": {"ref_kind": "view", "ref": d["view"]["digest"][:16]},
            "did": "不是我做的", "act_type": "实际执行", "derived": "由持仓变化推出", "note": "家人代操作", "client": "a1.0.0"}
    r = e.call("POST", "/m/v1/me/actions", body)
    assert r.status == 200, r.body
    rows = us.user_chain(e.world.ledger_dir, "u01").read()
    assert rows[-1]["act_type"] == "实际执行" and rows[-1]["derived"] == "由持仓变化推出" and rows[-1]["did"] == "不是我做的"
    bad = dict(body, idem=secrets.token_hex(16), note="成本 30万元")
    assert e.call("POST", "/m/v1/me/actions", bad).status == 422
    bad = dict(body, idem=secrets.token_hex(16), act_type=None, derived=None, did="照做")
    assert e.call("POST", "/m/v1/me/actions", bad).json["code"] == "actual"
    r = e.action()                                                          # 冻结项的旧请求：事件里没有新键
    assert r.status == 200 and "act_type" not in us.user_chain(e.world.ledger_dir, "u01").read()[-1]
    audit = (e.state.root / "audit.jsonl").read_text()
    assert "me/holdings_actions" in audit and "家人代操作" not in audit and "page_raw" not in audit


def test_gateway_fallback_mode_refuses_actual_execution(tmp_path, shm, db, ref, monkeypatch):
    e = _gw(tmp_path, shm)
    d = _task_into(e, shm, db, ref, monkeypatch)
    body = {"idem": secrets.token_hex(16), "item_id": d["items"][0]["decision_item_id"], "view_ref": {"ref_kind": "view", "ref": d["view"]["digest"][:16]},
            "did": "确认", "act_type": "实际执行", "derived": "由持仓变化推出", "client": "a1.0.0"}
    r = e.call("POST", "/m/v1/me/actions", body)
    assert r.status == 422 and r.json["code"] == "not_yet"
    assert e.call("POST", "/m/v1/me/actions", dict(body, item_id=po0(), view_ref=None)).json["code"] == "not_yet"     # 冻结项带了 act_type 也一样
    assert not (e.world.ledger_dir / "users").exists()


def po0():
    from test_mobile_gateway import PO
    return PO[0]
