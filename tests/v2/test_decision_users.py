"""V2 D1 增补 W、W13、W14、W15：按用户的动作链、“显示”回执、动作所见版本、跨链校验。

全部用临时目录里的合成账本，不写生产主链，不打开个人目录（沿用导出测试的文件审计钩子）。
篡改测试分两类：不重算哈希的（链自身的检查就该抓住），和把整条链重算一遍哈希、连链头一起改掉的
（只有跨链检查抓得住）。后一类每一种都对应增补里的一条规则。
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from test_mobile_export import _touched

from quantmind.v2.decision_ledger import chain as chain_mod
from quantmind.v2.decision_ledger import report as rp
from quantmind.v2.decision_ledger import users as us
from quantmind.v2.decision_ledger.__main__ import main as cli
from quantmind.v2.decision_ledger.chain import (
    GENESIS,
    KINDS,
    LINE_SEPARATORS,
    Chain,
    ChainError,
    DuplicateKeyError,
    canonical,
    line_hash_ok,
    record_hash,
)
from quantmind.v2.decision_ledger.freeze import make_item
from quantmind.v2.decision_ledger.privacy import PrivacyError, assert_user_text
from quantmind.v2.decision_ledger.timing import Calendar, iso

REPO = Path(__file__).resolve().parents[2]
DAYS = [str(d.date()) for d in pd.bdate_range("2026-10-01", "2027-04-30")]
D0, D, NEXT = "2026-11-05", "2026-11-06", "2026-11-09"
T0 = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)                 # 冻结：北京 11-07 01:00
T1 = datetime(2026, 11, 6, 18, 0, tzinfo=UTC)                 # 记录：结果可见之前
PO = [f"{D}:paper_orders:600000.SH:buy", f"{D}:paper_orders:000001.SZ:sell", f"{D}:paper_orders:600036.SH:buy"]
CARD = f"card:{D}:paper_orders"
PM = f"{D}:premarket:600109.SH:candidate"
DIGEST = "ab" * 32
PV = f"pv:{DIGEST[:16]}:{'cd' * 8}"
CLI_KEYS = {"kind", "item_id", "decision_date", "did", "falsify", "fraction", "note", "act_deadline", "late", "schema", "seq", "recorded_at", "prev_hash",
            "hash"}
W4_KEYS = CLI_KEYS | {"key", "view_ref", "seen_seq", "confidence", "client", "falsify_code"}


@pytest.fixture(autouse=True)
def no_personal_dir(monkeypatch):
    monkeypatch.delenv("QM_DECISION_USER_CHAIN", raising=False)
    _touched.clear()
    yield
    assert _touched == []


@pytest.fixture
def cal():
    return Calendar(DAYS)


def freeze(cal, d, section, items):
    return {"kind": "freeze", "key": f"freeze:{d}:{section}", "decision_date": d, "section": section, "status": "ok", "next_session": cal.next_session(d),
            "result_visible_at": iso(cal.result_visible_at(d)), "items": items, "context": {}, "source": {"kind": "file"}, "shown_to_user": True,
            "computed_at_freeze": False}


class Led:
    """一套临时账本：主链（两个决策日）、views/ 链（一条 view 事件）。now 可以拨。"""

    def __init__(self, root: Path, cal: Calendar):
        self.root, self.cal, self.now = root, cal, [T0]
        self.main = Chain(root, clock=lambda: self.now[0])
        self.main.append(freeze(cal, D0, "paper_orders", []))                                   # 非调仓日：空的合并卡
        self.main.append(freeze(cal, D, "paper_orders", [
            make_item(D, "paper_orders", "600000.SH", "buy", "buy", "buy", name="浦发银行", rationale="目标第 3 名"),
            make_item(D, "paper_orders", "000001.SZ", "sell", "sell", "sell", name="平安银行", rationale="跌出目标"),
            make_item(D, "paper_orders", "600036.SH", "buy", "buy", "buy", name="招商银行", rationale="目标第 5 名")]))
        self.main.append(freeze(cal, D, "premarket", [make_item(D, "premarket", "600109.SH", "candidate", "buy", "none", name="国金证券")]))
        self.views = Chain(root / "views", clock=lambda: self.now[0])
        self.views.append({"kind": "view", "key": f"view:diagnosis:{D}:{DIGEST}", "page": "diagnosis", "decision_date": D, "digest": DIGEST})
        self.now[0] = T1

    def ref(self, section="paper_orders", d=D) -> str:
        return next(r["hash"][:16] for r in self.main.read() if r["kind"] == "freeze" and (r["decision_date"], r["section"]) == (d, section))

    def rows(self) -> tuple[list, list]:
        return self.main.read(), self.views.read()

    def seen(self, item=PO[0], uid="u01", ref=None, kind="freeze", client="a1.0.0"):
        m, v = self.rows()
        return us.write_seen(self.root, uid, ref_kind=kind, ref=ref or self.ref(), item_id=item, client=client, main_rows=m, view_rows=v,
                             clock=lambda: self.now[0])

    def act(self, item=PO[0], uid="u01", **kw):
        m, v = self.rows()
        sec = kw.pop("section", "paper_orders")
        args = {"idem": secrets.token_hex(16), "item_id": item, "view_ref": {"ref_kind": "freeze", "ref": self.ref(sec)}, "did": "照做",
                "client": "a1.0.0"} | kw
        return us.write_action(self.root, uid, self.cal, main_rows=m, view_rows=v, clock=lambda: self.now[0], **args)

    def chain(self, uid="u01") -> Chain:
        return us.user_chain(self.root, uid)

    def verify(self, uid="u01") -> dict:
        m, v = self.rows()
        return us.verify_user(self.root, uid, self.cal, main_rows=m, view_rows=v)


@pytest.fixture
def led(tmp_path, cal):
    return Led(tmp_path / "led", cal)


def rewrite(chain: Chain, rows: list[dict], rehash: bool = True) -> None:
    """把一条链整个重写。rehash=True：seq、prev_hash、hash、head 全部重算，哈希链自己是自洽的。"""
    out, prev = [], GENESIS
    for i, r in enumerate(rows, 1):
        r = dict(r)
        if rehash:
            r["seq"], r["prev_hash"] = i, prev
            r["hash"] = prev = record_hash(prev, r)
        out.append(r)
    if chain.path.exists():
        os.chmod(chain.path, 0o644)
    chain.path.write_text("".join(canonical(r) + "\n" for r in out), encoding="utf-8")
    if rehash and out:
        chain.head_path.write_text(json.dumps({"seq": out[-1]["seq"], "hash": out[-1]["hash"], "recorded_at": out[-1]["recorded_at"]}))


# ---------------------------------------------------------------------------- W1、W2：目录与链
def test_user_chain_accepts_only_seen_and_user_action_and_main_chain_refuses_seen(led):
    assert us.USER_KINDS == ("seen", "user_action", "void") and KINDS == ("freeze", "drift", "user_action", "score", "view")      # 主链的事件类型没有动
    uc = us.user_chain(led.root, "u01")
    for kind in ("freeze", "drift", "score", "view"):
        with pytest.raises(ChainError):
            uc.append({"kind": kind, "key": "x"})
    with pytest.raises(ChainError):
        led.main.append({"kind": "seen", "key": "seen:freeze:x:y", "item_id": PO[0]})
    with pytest.raises(ChainError):
        led.views.append({"kind": "seen", "key": "seen:freeze:x:y", "item_id": PO[0]})
    for bad in ("u1", "owner", "../u01", "u01/x", "U01", ""):
        with pytest.raises(ValueError):
            us.user_chain(led.root, bad)
    assert not us.users_dir(led.root).exists() and us.list_uids(led.root) == []


def test_layout_gitignore_and_no_uid_inside_events(led):
    led.seen()
    led.act()
    led.act(uid="u02")
    d = us.users_dir(led.root)
    assert (d / ".gitignore").read_text() == "*\n"
    assert sorted(x.name for x in d.iterdir()) == [".gitignore", "u01", "u02"] and us.list_uids(led.root) == ["u01", "u02"]
    # 合并 D1-V 之后每条链都带键索引（index/、index.json）和一份只忽略索引的 .gitignore；它们是缓存，删掉会重建
    assert sorted(x.name for x in (d / "u01").iterdir()) == [".gitignore", ".lock", "chain.jsonl", "head.json", "index", "index.json"]
    assert "index/" in (d / "u01/.gitignore").read_text() and json.loads((d / "u01/index.json").read_text())["n_keys"] == 2
    for uid in ("u01", "u02"):
        text = (d / uid / "chain.jsonl").read_text()
        assert "u01" not in text and "u02" not in text and '"uid"' not in text        # 单条事件离开目录后看不出是谁的
    assert len(led.chain("u01").read()) == 2 and len(led.chain("u02").read()) == 1    # 两个人的链互不相干
    assert [r["kind"] for r in led.main.read()] == ["freeze"] * 3                      # 主链一条都没多


def test_deleting_one_user_leaves_everything_else_verifiable(led):
    led.seen()
    led.act()
    led.seen(uid="u02")
    led.act(CARD, uid="u02")
    shutil.rmtree(us.users_dir(led.root) / "u02")                                      # 增补 W2：停用一个成员 = 删掉整条链
    assert led.main.verify(led.cal)["ok"] and led.views.verify(led.cal)["ok"] and led.verify("u01")["ok"]
    m, v = led.rows()
    assert list(us.verify_all(led.root, led.cal, main_rows=m, view_rows=v)) == ["u01"]


# ---------------------------------------------------------------------------- W3：seen
def test_seen_event_fields_and_first_only(led):
    rec, first = led.seen()
    assert first is True
    assert set(rec) == {"kind", "key", "ref_kind", "ref", "item_id", "decision_date", "client", "schema", "seq", "recorded_at", "prev_hash", "hash"}
    assert rec["key"] == f"seen:freeze:{led.ref()}:{PO[0]}" and rec["decision_date"] == D and rec["recorded_at"] == iso(T1)
    led.now[0] = T1 + timedelta(minutes=5)
    again, first = led.seen()
    assert first is False and again == rec and len(led.chain().read()) == 1            # 同一版本的同一张卡只记第一次
    rec2, first = led.seen(PO[1])
    assert first is True and rec2["seq"] == 2
    card, first = led.seen(CARD)
    assert first and card["item_id"] == CARD and card["key"] == f"seen:freeze:{led.ref()}:{CARD}" and card["decision_date"] == D
    pv, first = led.seen(PV, ref=DIGEST[:16], kind="view")
    assert first and pv["ref_kind"] == "view" and pv["decision_date"] == D
    assert led.verify()["ok"]


@pytest.mark.parametrize(("kw", "code"), [
    ({"ref": "0" * 16}, "version"),                                                    # 版本不存在
    ({"item": PM}, "version"),                                                         # 条目不属于那条冻结事件
    ({"item": f"{D}:paper_orders:999999.SH:buy"}, "version"),
    ({"item": f"card:{D}:premarket", "section": "premarket"}, "card"),                 # 这一段没有合并卡（W15.5）
    ({"item": f"card:{D0}:paper_orders"}, "version"),                                  # 卡片编号与版本对不上
    ({"item": f"card:{D0}:paper_orders", "d": D0}, "empty_card"),                      # 空的合并卡（W14.5）
    ({"item": PV, "ref": "ef" * 8, "kind": "view"}, "version"),                        # 摘要前缀与编号不符
    ({"item": f"pv:{'ef' * 8}:{'cd' * 8}", "ref": "ef" * 8, "kind": "view"}, "version"),      # views/ 链里没有这个摘要
    ({"item": PO[0], "kind": "view"}, "version"),
    ({"kind": "score"}, "format"), ({"ref": "xyz"}, "format"), ({"item": 12}, "format"), ({"client": "a b"}, "format"),
])
def test_seen_is_refused_and_nothing_is_written(led, kw, code):
    kw = dict(kw)
    ref = kw.pop("ref", None) or led.ref(kw.pop("section", "paper_orders"), kw.pop("d", D))
    with pytest.raises(us.RefusedError) as e:
        led.seen(kw.pop("item", PO[0]), ref=ref, **kw)
    assert e.value.code == code
    assert not us.users_dir(led.root).exists()                                         # 拒绝的请求连目录都不建


# ---------------------------------------------------------------------------- W4：动作的新字段
def test_action_fields_seen_seq_and_no_receipt(led):
    recs, replay = led.act(PO[1])                                                      # 没有回执的动作照样写入
    a = recs[0]
    assert replay is False and len(recs) == 1 and set(a) == W4_KEYS and a["seen_seq"] is None and a["late"] is False
    assert a["view_ref"] == {"ref_kind": "freeze", "ref": led.ref()} and a["client"] == "a1.0.0" and a["confidence"] is None
    assert a["key"].startswith("act:") and us.IDEM_RE.match(a["key"][4:]) and a["act_deadline"] == "2026-11-09T15:00:00.000000+08:00"
    s, _ = led.seen(PO[0])
    recs, _ = led.act(PO[0], confidence="高", falsify_code="below_ma20", falsify="跌破 20 日线就认错", did="部分照做", fraction=0.5, note="先做一半")
    a = recs[0]
    assert a["seen_seq"] == s["seq"] and (a["confidence"], a["falsify_code"], a["fraction"], a["did"]) == ("高", "below_ma20", 0.5, "部分照做")
    card, _ = led.seen(CARD)
    recs, _ = led.act(PO[2])                                                           # 条目级没有时认卡片级的（W13.2、W15.4）
    assert recs[0]["seen_seq"] == card["seq"]
    recs, _ = led.act(PM, section="premarket")                                         # 别的段没有合并卡，就是没有回执
    assert recs[0]["seen_seq"] is None
    pv, _ = led.seen(PV, ref=DIGEST[:16], kind="view")
    recs, _ = led.act(PV, view_ref={"ref_kind": "view", "ref": DIGEST[:16]})           # 个人持仓的行也写到用户自己的链（W1）
    assert recs[0]["seen_seq"] == pv["seq"] and recs[0]["decision_date"] == D
    assert led.verify()["ok"] and [r["kind"] for r in led.views.read()] == ["view"]


def test_action_idempotent_replay_returns_the_first_result(led):
    idem = secrets.token_hex(16)
    first, replay = led.act(idem=idem)
    assert replay is False
    led.now[0] = T1 + timedelta(hours=1)
    again, replay = led.act(idem=idem, did="不照做", confidence="低")                   # 内容不同也返回第一次的结果，不写第二条（W4）
    assert replay is True and again == first and len(led.chain().read()) == 1
    out = []
    idem2 = secrets.token_hex(16)

    def go():
        out.append(led.act(CARD, idem=idem2))
    ts = [threading.Thread(target=go) for _ in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(out) == 5 and len(led.chain().read()) == 1 + 3
    assert len({json.dumps(r, sort_keys=True, ensure_ascii=False) for r, _ in out}) == 1 and sorted(x for _, x in out) == [False, True, True, True, True]
    assert led.verify()["ok"]


@pytest.mark.parametrize("kw", [
    {"idem": "abc"}, {"idem": "A" * 32}, {"idem": secrets.token_urlsafe(16)}, {"idem": None}, {"did": "followed"}, {"fraction": 0.5},
    {"did": "部分照做", "fraction": 1.0}, {"did": "部分照做", "fraction": True}, {"confidence": "很高"}, {"falsify_code": "lag_pool_20d"},
    {"client": ""}, {"note": 3}, {"view_ref": {"ref_kind": "freeze"}}, {"view_ref": {"ref_kind": "freeze", "ref": "0" * 16}},
    {"item_id": CARD, "view_ref": None}, {"item_id": f"{D}:paper_orders:999999.SH:buy", "view_ref": None},
])
def test_action_is_refused_and_nothing_is_written(led, kw):
    with pytest.raises(us.RefusedError):
        led.act(**({"item": kw.pop("item_id")} if "item_id" in kw else {}), **kw)
    assert not us.users_dir(led.root).exists()


def test_action_text_gate(led):
    for k in ("note", "falsify"):
        with pytest.raises(PrivacyError):
            led.act(**{k: "成本 30万元 以下再说"})
    assert not us.users_dir(led.root).exists()


def test_late_is_decided_by_the_server_clock(led):
    led.now[0] = datetime(2026, 11, 9, 7, 0, 1, tzinfo=UTC)                            # 北京 11-09 15:00:01
    recs, _ = led.act()
    assert recs[0]["late"] is True and led.verify()["ok"]


# ---------------------------------------------------------------------------- W13.2、W14：合并卡
def test_merged_card_writes_one_action_per_item_atomically(led):
    card, _ = led.seen(CARD)
    idem = secrets.token_hex(16)
    recs, replay = led.act(CARD, idem=idem, confidence="中", falsify_code="earnings_miss")
    frozen = next(r for r in led.main.read() if r["kind"] == "freeze" and (r["decision_date"], r["section"]) == (D, "paper_orders"))
    assert replay is False and [r["item_id"] for r in recs] == [it["item_id"] for it in frozen["items"]] == PO      # 条目清单和顺序取自冻结事件
    assert [r["seq"] for r in recs] == [2, 3, 4] and len({r["recorded_at"] for r in recs}) == 1
    for i, r in enumerate(recs):
        assert set(r) == W4_KEYS | {"batch"} and r["batch"] == {"id": idem, "n": 3, "i": i} and r["key"] == f"act:{idem}:{i:03d}"
        assert r["seen_seq"] == card["seq"]
        for k in us.BATCH_SAME:
            assert r[k] == recs[0][k], k
    again, replay = led.act(CARD, idem=idem)
    assert replay is True and again == recs and len(led.chain().read()) == 4
    single, _ = led.act(PO[1], did="不照做")                                           # 展开卡片逐条记：单条没有 batch
    assert "batch" not in single[0] and single[0]["key"].count(":") == 1
    assert led.verify()["ok"]


def test_batch_is_all_or_nothing(led, monkeypatch):
    real = os.write
    calls = []

    def boom(fd, data):
        if b'"user_action"' in data:
            calls.append(data.count(b"\n"))
            raise OSError("磁盘满了")
        return real(fd, data)
    monkeypatch.setattr(os, "write", boom)
    with pytest.raises(OSError):
        led.act(CARD)
    monkeypatch.setattr(os, "write", real)
    assert calls == [3]                                                                # 整批是一次 write
    assert led.chain().read() == [] and not led.chain().head_path.exists()
    uc = us.user_chain(led.root, "u01", clock=lambda: T1)
    good = {"kind": "user_action", "key": "act:" + "1" * 32, "item_id": PO[0], "decision_date": D, "did": "照做", "act_deadline": iso(T1)}
    for bad in ({**good, "key": "act:" + "2" * 32, "shares": 100},                    # 隐私闸
                {**good, "key": "act:" + "3" * 32, "kind": "freeze"},                  # 这条链不收的事件类型
                {**good},                                                              # 批内重复的唯一键
                {**good, "key": "act:" + "4" * 32, "late": False}):                    # 受保护字段
        with pytest.raises((ValueError, ChainError)):
            uc.append_many([good, bad])
        assert uc.read() == []
    with pytest.raises(ChainError):
        uc.append_many([])
    uc.append_many([good])
    with pytest.raises(DuplicateKeyError):
        uc.append_many([{**good, "key": "act:" + "5" * 32}, good])                     # 已经在链上的键：整批不写
    assert len(uc.read()) == 1


# ---------------------------------------------------------------------------- W5、W14.3、W15：校验
def healthy(led: Led) -> list[dict]:
    """seq 1 条目回执；2 单条动作（带回执）；3 卡片回执；4–6 合并卡一批；7 pv 回执；8 pv 动作；9 没有回执的单条动作。"""
    led.seen(PO[0])
    led.act(PO[0], confidence="高")
    led.seen(CARD)
    led.act(CARD, confidence="中")
    led.seen(PV, ref=DIGEST[:16], kind="view")
    led.act(PV, view_ref={"ref_kind": "view", "ref": DIGEST[:16]})
    led.act(PM, section="premarket")
    rows = led.chain().read()
    assert [r["kind"] for r in rows] == ["seen", "user_action", "seen", "user_action", "user_action", "user_action", "seen", "user_action", "user_action"]
    assert led.verify()["ok"] and led.verify()["n"] == 9
    return rows


def _set(i, **kw):
    def f(rows, led):
        rows[i - 1].update(kw)
    return f


def _vref(i, ref):
    def f(rows, led):
        rows[i - 1]["view_ref"] = {"ref_kind": rows[i - 1]["view_ref"]["ref_kind"], "ref": ref}
    return f


def _seen_ref(i, ref):
    def f(rows, led):
        r = rows[i - 1]
        r["ref"], r["key"] = ref, f"seen:{r['ref_kind']}:{ref}:{r['item_id']}"
    return f


def _swap(i, j):
    def f(rows, led):
        rows[i - 1], rows[j - 1] = rows[j - 1], rows[i - 1]
    return f


def _drop(i):
    return lambda rows, led: rows.pop(i - 1)


def _dup(i, **kw):
    def f(rows, led):
        rows.append(copy.deepcopy(rows[i - 1]) | kw)
    return f


def _batch(row, **kw):
    def f(rows, led):
        rows[row - 1]["batch"] = rows[row - 1]["batch"] | kw
    return f


def _insert_seen_inside_batch(rows, led):
    rows.insert(4, {**rows[0], "item_id": PO[1], "key": f"seen:freeze:{led.ref()}:{PO[1]}"})


def _card_seen_on_plain_section(rows, led):
    ref = led.ref("premarket")
    rows[2].update(item_id=f"card:{D}:premarket", ref=ref, key=f"seen:freeze:{ref}:card:{D}:premarket")
    for r in rows[3:6]:
        r["seen_seq"] = None


# 每一种：改完之后整条链重算哈希、改掉链头，链自身是自洽的。只有跨链检查抓得住。
REHASHED = {
    "回执指向不存在的版本": (_seen_ref(1, "0" * 16), "回执指向的版本在账本里找不到"),
    "回执的条目不属于那条冻结事件": (_set(1, item_id=PM, key="x"), "回执指向的版本在账本里找不到"),
    "回执的决策日被改": (_set(1, decision_date=D0), "回执的决策日与被指认的事件不一致"),
    "回执的唯一键与内容不符": (_set(1, key=f"seen:freeze:{'1' * 16}:{PO[0]}"), "回执的唯一键与内容不符"),
    "非合并卡的段出现卡片回执": (_card_seen_on_plain_section, "回执指向的版本在账本里找不到"),
    "pv 回执的摘要不在 views 链里": (_seen_ref(7, "ef" * 8), "回执指向的版本在账本里找不到"),
    "动作指向主链里没有的决策": (_set(9, item_id=f"{D}:premarket:999999.SH:candidate"), "用户动作指向账本里没有的决策"),
    "动作的所见版本不存在": (_vref(9, "0" * 16), "动作的所见版本在账本里找不到"),
    "动作的所见版本是别的卡的": (_vref(2, "PLACEHOLDER"), "动作的所见版本在账本里找不到"),
    "seen_seq 指向别的卡的回执": (_set(9, seen_seq=1), "seen_seq 没有指向"),
    "seen_seq 指向不存在的行": (_set(2, seen_seq=99), "seen_seq 没有指向"),
    "seen_seq 指向一条动作": (_set(9, seen_seq=2), "seen_seq 没有指向"),
    "回执排到了动作后面": (_swap(1, 2), "seen_seq 没有指向"),
    "半批：少了最后一条": (_drop(6), "应有 3 条"),
    "半批：少了中间一条": (_drop(5), "应有 3 条"),
    "批内序号重复": (_batch(6, i=1), "应有 3 条"),
    "批的 n 被改小": (lambda rows, led: [r.update(batch=r["batch"] | {"n": 2}) for r in rows[3:5]] and rows.pop(5), "条目与被指认的冻结事件的条目不一致"),
    "批内 did 不一致": (_set(5, did="不照做"), "同一批里的 did 不一致"),
    "批内信心不一致": (_set(5, confidence="高"), "同一批里的 confidence 不一致"),
    "批内备注不一致": (_set(5, note="另有想法"), "同一批里的 note 不一致"),
    "批内条目被换": (_set(5, item_id=PO[0]), "条目与被指认的冻结事件的条目不一致"),
    "批的键与序号不符": (_set(5, key="act:" + "9" * 32), "唯一键与批号、序号不符"),
    "批中间插进一条别的事件": (_insert_seen_inside_batch, "seq 不连续"),
    "重放：同一条动作换个键再写一遍": (_dup(5, key="act:" + "8" * 32 + ":001"), "应有 3 条"),
    "重放：同一条回执再写一遍": (_dup(1), "重复的唯一键"),
    "用户链里混进别的事件类型": (lambda rows, led: rows.append({"kind": "score", "key": "score:x", "recorded_at": rows[-1]["recorded_at"]}), "用户链里不该有 score 事件"),
    "late 被改": (_set(2, late=True), "late 与时间不符"),
    "截止时刻被改": (_set(9, act_deadline="2026-11-10T15:00:00.000000+08:00"), "act_deadline 与日历不符"),
    "金额混进备注": (_set(9, note="成本 30万元"), "金额样式"),
}


@pytest.mark.parametrize("name", sorted(REHASHED))
def test_verify_catches_tamper_even_after_full_rehash(led, name):
    rows = healthy(led)
    mutate, expect = REHASHED[name]
    if name == "动作的所见版本是别的卡的":
        mutate = _vref(2, led.ref("premarket"))
    mutate(rows, led)
    rewrite(led.chain(), rows, rehash=True)
    v = led.verify()
    assert not v["ok"] and any(expect in e for e in v["errors"]), (name, v["errors"])
    assert led.main.verify(led.cal)["ok"] and led.views.verify(led.cal)["ok"]          # 别的链不受影响


RAW = {
    "改一行的内容": (_set(2, did="不照做"), "内容与 hash 不符"),
    "删掉中间一行": (_drop(3), "seq ="),
    "两行对调": (_swap(2, 3), "seq ="),
    "尾部截断（链头没动）": (_drop(9), "尾部被截断"),
    "尾部截断两行": (lambda rows, led: [rows.pop(), rows.pop()], "尾部被截断"),
    "重放最后一行": (_dup(9), "重复的唯一键"),
    "重放第一行": (_dup(1), "prev_hash 对不上"),
}


@pytest.mark.parametrize("name", sorted(RAW))
def test_verify_catches_raw_tamper(led, name):
    rows = healthy(led)
    mutate, expect = RAW[name]
    mutate(rows, led)
    rewrite(led.chain(), rows, rehash=False)
    v = led.verify()
    assert not v["ok"] and any(expect in e for e in v["errors"]), (name, v["errors"])


def test_truncated_batch_with_head_fixed_is_still_caught(led):
    """哈希链抓不住“截掉尾部再把链头改回去”（D1 已知的限制）。但截在一批中间时，W14.3 的整批检查抓得住。"""
    led.seen(CARD)
    led.act(CARD)
    rows = led.chain().read()
    rewrite(led.chain(), rows[:-1], rehash=True)
    v = led.verify()
    assert not v["ok"] and any("应有 3 条" in e for e in v["errors"])
    rewrite(led.chain(), rows[:1], rehash=True)                                        # 截在批的边界上：抓不住，如实记下
    assert led.verify()["ok"]


def test_cross_chain_references_must_exist_in_the_other_chains(led):
    healthy(led)
    main = led.main.read()
    rewrite(led.main, [r for r in main if r.get("section") != "premarket"], rehash=True)        # 删掉主链里被指认的冻结事件
    assert led.main.verify(led.cal)["ok"]                                                        # 主链自己看不出来
    v = led.verify()
    assert not v["ok"] and any("用户动作指向账本里没有的决策" in e for e in v["errors"]) and any("所见版本在账本里找不到" in e for e in v["errors"])
    rewrite(led.main, main, rehash=True)
    assert led.verify()["ok"]
    shutil.rmtree(led.root / "views")                                                            # views/ 链整个没了
    v = led.verify()
    assert not v["ok"] and any("回执指向的版本在账本里找不到" in e for e in v["errors"])
    m, _ = led.rows()
    rewrite(led.main, [{**r, "items": r["items"][:2]} if r.get("section") == "paper_orders" and r["decision_date"] == D else r for r in m], rehash=True)
    assert any("条目与被指认的冻结事件的条目不一致" in e or "找不到" in e for e in led.verify()["errors"])


def test_verify_on_missing_or_broken_user_chain(led):
    assert led.verify("u09") == {"ok": True, "n": 0, "errors": [], "warnings": [], "head": None, "n_void": 0, "n_tail_repairs": 0, "n_tail_repairs_unfinished": 0}
    led.act()
    led.chain().path.chmod(0o644)
    led.chain().path.write_text("{不是 JSON\n")
    v = led.verify()
    assert not v["ok"] and v["n"] == 0


# ---------------------------------------------------------------------------- 主链：verify 的结果不变
def _old_chain_module():
    """合入 W 之前的 chain.py（提交 6851bf3），原样取出来当对照。"""
    src = subprocess.run(["git", "-C", str(REPO), "show", "6851bf3:quantmind/v2/decision_ledger/chain.py"], capture_output=True, text=True, check=True).stdout
    assert "append_many" not in src and "ext_items" not in src
    spec = importlib.util.spec_from_loader("old_chain", loader=None)
    mod = importlib.util.module_from_spec(spec)
    exec(compile(src, "old_chain.py", "exec"), mod.__dict__)                           # noqa: S102  仓库自己的历史版本
    return mod


def _main_chain_with_everything(root: Path, cal: Calendar) -> Chain:
    now = [T0]
    ch = Chain(root, clock=lambda: now[0])
    ch.append({"kind": "freeze", "decision_date": D, "section": "brain", "status": "missing", "next_session": NEXT,
               "result_visible_at": iso(cal.result_visible_at(D)), "reason": "没有备忘", "shown_to_user": True, "computed_at_freeze": False})
    ch.append(freeze(cal, D, "paper_orders", [make_item(D, "paper_orders", "600000.SH", "buy", "buy", "buy", name="浦发银行")]))
    ch.append(freeze(cal, D, "veto", [make_item(D, "veto", "600001.SH", "r1", "sell", "none")]))
    ch.append({"kind": "view", "key": f"view:diagnosis:{D}:{DIGEST}", "page": "diagnosis", "decision_date": D, "digest": DIGEST})
    ch.append({"kind": "drift", "key": f"drift:{D}:veto:1", "decision_date": D, "section": "veto", "note": "变了", "old_sha256": "a" * 64, "new_sha256": "b" * 64})
    now[0] = T1
    for item in (f"{D}:paper_orders:600000.SH:buy", PV):                               # W 之前写在主链里的用户动作
        ch.append({"kind": "user_action", "item_id": item, "decision_date": D, "did": "照做", "falsify": None, "fraction": None, "note": None,
                   "act_deadline": "2026-11-09T15:00:00.000000+08:00"})
    now[0] = datetime(2026, 11, 9, 8, 0, tzinfo=UTC)
    ch.append({"kind": "user_action", "item_id": f"{D}:paper_orders:600000.SH:buy", "decision_date": D, "did": "不照做", "falsify": None, "fraction": 0.5,
               "note": None, "act_deadline": "2026-11-09T15:00:00.000000+08:00"})
    ch.append({"kind": "score", "key": f"score:{D}:veto:1", "decision_date": D, "section": "veto", "h": 1, "exit_date": NEXT, "rows": [], "rule": "dl-score-v1"})
    now[0] = datetime(2026, 11, 10, 8, 0, tzinfo=UTC)                                  # 补建的冻结
    ch.append(freeze(cal, D, "premarket", [make_item(D, "premarket", "600109.SH", "candidate", "buy", "none")]))
    return ch


MAIN_TAMPER = {
    "不动": lambda rows: None,
    "改内容": lambda rows: rows[1].update(section="brain"),
    "删一行": lambda rows: rows.pop(2),
    "对调": lambda rows: rows.insert(0, rows.pop(1)),
    "截尾": lambda rows: rows.pop(),
    "重放": lambda rows: rows.append(dict(rows[4])),
    "孤儿动作": lambda rows: rows[5].update(item_id="x:y:z:w"),
    "改 late": lambda rows: rows[7].update(late=False),
    "改 backfilled": lambda rows: rows[9].update(backfilled=False),
    "金额": lambda rows: rows[4].update(note="30万元"),
}


@pytest.mark.parametrize("name", sorted(MAIN_TAMPER))
@pytest.mark.parametrize("rehash", [False, True])
def test_main_chain_verify_is_unchanged_by_w(tmp_path, cal, name, rehash):
    """同一条主链（五种事件都有，含 W 之前的用户动作），用合入 W 之前的 chain.py 和现在的各校验一遍，结果逐字相同。"""
    old = _old_chain_module()
    ch = _main_chain_with_everything(tmp_path / "led", cal)
    rows = ch.read()
    assert len(rows) == 10 and {r["kind"] for r in rows} == set(KINDS)
    MAIN_TAMPER[name](rows)
    rewrite(ch, rows, rehash=rehash)
    for c in (cal, None):
        new_v, old_v = Chain(tmp_path / "led").verify(c), old.Chain(tmp_path / "led").verify(c)
        assert new_v == old_v, (name, rehash)
        if not rehash:                               # 重算过哈希的截尾、删行是 D1 已知抓不住的；这里只要求新旧一致
            assert new_v["ok"] is (name == "不动")


def test_append_writes_byte_identical_records_to_the_old_implementation(tmp_path, cal):
    old = _old_chain_module()
    a = _main_chain_with_everything(tmp_path / "new", cal)
    now = [T0]
    b = old.Chain(tmp_path / "old", clock=lambda: now[0])
    for r in a.read():
        now[0] = datetime.fromisoformat(r["recorded_at"])
        b.append({k: v for k, v in r.items() if k not in old.PROTECTED})
    assert (tmp_path / "old/chain.jsonl").read_bytes() == (tmp_path / "new/chain.jsonl").read_bytes()
    assert json.loads((tmp_path / "old/head.json").read_text()) == json.loads((tmp_path / "new/head.json").read_text())
    assert (tmp_path / "new/chain.jsonl").stat().st_mode & 0o777 == 0o444


# ---------------------------------------------------------------------------- 读：合并（W1、W15.6）
def test_merged_actions_for_the_owner(led):
    led.now[0] = T1
    led.main.append({"kind": "user_action", "item_id": PO[0], "decision_date": D, "did": "不照做", "falsify": None, "fraction": None, "note": None,
                     "act_deadline": "2026-11-09T15:00:00.000000+08:00"})              # W 之前：写在主链里
    led.now[0] = T1 + timedelta(minutes=10)
    led.act(PO[0])
    led.act(PO[1], uid="u02")
    acts = us.merged_actions(led.main.read(), led.views.read(), led.chain("u01").read())
    assert [a["did"] for a in acts[PO[0]]] == ["不照做", "照做"] and PO[1] not in acts  # 按时间；别人的动作不在里面
    assert list(us.merged_actions([], [], led.chain("u02").read())) == [PO[1]]


# ---------------------------------------------------------------------------- 命令行与开关（W10、W15.1）
@pytest.fixture
def cli_env(led, monkeypatch):
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(led.root))
    monkeypatch.setattr(Calendar, "load", classmethod(lambda c, lake=None: Calendar(DAYS)))
    return led


def test_cli_default_is_the_fallback_path(cli_env, capsys):
    led = cli_env
    assert us.enabled() is False
    assert cli(["act", "--item", PO[0], "--did", "照做"]) == 0
    rows = led.main.read()
    assert rows[-1]["kind"] == "user_action" and set(rows[-1]) == CLI_KEYS and not us.users_dir(led.root).exists()      # 与以前逐字相同，没有新字段
    assert cli(["verify"]) == 0
    assert "users" not in json.loads(capsys.readouterr().out.splitlines()[-1])


def test_cli_with_the_switch_writes_the_owner_chain(cli_env, capsys, monkeypatch):
    led = cli_env
    monkeypatch.setenv("QM_DECISION_USER_CHAIN", "1")
    n = len(led.main.read())
    assert cli(["act", "--item", PO[0], "--did", "不照做", "--falsify", "跌破 20 日线"]) == 0
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["chain"] == "users/u01" and len(led.main.read()) == n                   # 主链没有多
    a = led.chain().read()[0]
    assert (a["client"], a["view_ref"], a["seen_seq"], a["did"], a["falsify"]) == ("cli", None, None, "不照做", "跌破 20 日线") and set(a) == W4_KEYS
    assert cli(["act", "--item", "nope", "--did", "照做"]) == 2 and cli(["act", "--item", CARD, "--did", "照做"]) == 2
    assert cli(["act", "--item", PO[0], "--did", "照做", "--note", "成本 30万元"]) == 2 and len(led.chain().read()) == 1
    assert cli(["verify"]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["users"]["u01"]["ok"] is True
    assert cli(["list", "--date", D]) == 0
    assert f"{PO[0]}\t浦发银行\tbuy\t实时\t用户：不照做" in capsys.readouterr().out
    rows = led.chain().read()
    rows[0]["did"] = "照做"
    rewrite(led.chain(), rows, rehash=False)
    assert cli(["verify"]) == 4                                                        # 任何一条链失败都是 4
    monkeypatch.delenv("QM_DECISION_USER_CHAIN")                                       # 关掉开关：新动作回到主链；已有的用户链照常校验
    rewrite(led.chain(), led.chain().read()[:0] + [a], rehash=True)
    assert cli(["act", "--item", PO[1], "--did", "照做"]) == 0
    assert led.main.read()[-1]["item_id"] == PO[1] and len(led.chain().read()) == 1 and cli(["verify"]) == 0


def test_users_module_is_stdlib_only_and_never_touches_holdings():
    text = (REPO / "quantmind/v2/decision_ledger/users.py").read_text(encoding="utf-8")
    imports = [x for x in text.splitlines() if x.startswith(("import ", "from "))]
    for bad in ("holdings", "pandas", "numpy", "sqlite3", "fastapi", "requests", "exits", "assistant", "mobile_"):
        assert not [x for x in imports if bad in x], bad


# ============================================================================ Judge B2 的条件（增补 W16）
def half_batch(led: Led) -> tuple[str, list[dict]]:
    """造一个只写进 2 条的 3 条批（哈希链自洽）。"""
    led.seen(CARD)
    idem = secrets.token_hex(16)
    led.act(CARD, idem=idem)
    rows = led.chain().read()
    rewrite(led.chain(), rows[:-1], rehash=True)
    return idem, led.chain().read()


def test_w16_void_recovers_an_incomplete_batch(led):
    idem, rows = half_batch(led)
    assert not led.verify()["ok"]
    led.now[0] = T1 + timedelta(minutes=30)
    v = us.write_void(led.root, "u01", idem, clock=lambda: led.now[0])
    assert set(v) == {"kind", "key", "batch_id", "reason", "schema", "seq", "recorded_at", "prev_hash", "hash"}
    assert (v["key"], v["batch_id"], v["reason"]) == (f"void:{idem}", idem, "incomplete_batch")
    res = led.verify()
    assert res["ok"] and res["n_void"] == 1                                              # 作废之后校验恢复
    m, vw_ = led.rows()
    acts = us.merged_actions(m, vw_, led.chain().read())
    assert acts == {}                                                                    # 被作废的批里的动作不算数
    assert [r["kind"] for r in us.live_rows(led.chain().read())] == ["seen", "void"]
    recs, _ = led.act(CARD)                                                              # 作废之后可以重新记：新的编号，新的一批
    assert len(recs) == 3 and led.verify()["ok"]
    acts = us.merged_actions(m, vw_, led.chain().read())
    assert sorted(acts) == sorted(PO) and all(len(x) == 1 for x in acts.values())


def test_w16_only_incomplete_batches_can_be_voided(led):
    led.seen(CARD)
    idem = secrets.token_hex(16)
    led.act(CARD, idem=idem)
    single, _ = led.act(PO[0])
    for bad, code in ((idem, "void"), (secrets.token_hex(16), "version"), (single[0]["key"][4:], "version"), ("x", "format"), (None, "format")):
        with pytest.raises(us.RefusedError) as ex:
            us.write_void(led.root, "u01", bad)
        assert ex.value.code == code                                                     # 完整的批、不存在的批号、单条动作，都不能作废
    assert [r["kind"] for r in led.chain().read()].count("void") == 0 and led.verify()["ok"]
    root2 = led.root.parent / "led2"
    idem2, _rows = half_batch(Led(root2, led.cal))
    later = T1 + timedelta(hours=1)
    us.write_void(root2, "u01", idem2, clock=lambda: later)
    with pytest.raises(us.RefusedError) as ex:                                           # 不能作废两次
        us.write_void(root2, "u01", idem2, clock=lambda: later)
    assert ex.value.code == "void"
    for chain in (led.main, led.views):                                                  # 主链和 views/ 链不收作废事件
        with pytest.raises(ChainError):
            chain.append({"kind": "void", "key": f"void:{idem}", "batch_id": idem, "reason": "incomplete_batch"})


VOID_TAMPER = {
    "作废一个完整的批": (lambda rows, idem: rows.append(_void_row(rows, idem)), "作废事件指向的是一个完整的批"),
    "作废一个不存在的批": (lambda rows, idem: rows.append(_void_row(rows, "7" * 32)), "作废事件指向的批号在本链里没有动作"),
    "作废事件的键与批号不符": (lambda rows, idem: (rows.pop(), rows.append(_void_row(rows, idem) | {"key": "void:" + "6" * 32})), "作废事件的格式不对"),
    "作废事件的原因被改": (lambda rows, idem: (rows.pop(), rows.append(_void_row(rows, idem) | {"reason": "看了结果不想要了"})), "作废事件的格式不对"),
    "作废之后这一批又写了动作": (lambda rows, idem: (rows.pop(), rows.insert(2, _void_row(rows, idem))), "作废之后这一批又写了动作"),
    "被作废的批里混进别的条目": (lambda rows, idem: (rows.pop(), rows[1].update(item_id=PM), rows.append(_void_row(rows, idem))), "不属于被指认的冻结事件"),
    "被作废的批里序号重复": (lambda rows, idem: (rows.pop(), rows[2].update(batch=rows[2]["batch"] | {"i": 0}, key=rows[1]["key"] + "x"), rows.append(_void_row(rows, idem))),
                    "序号重复或越界"),
    "被作废的批内字段不一致": (lambda rows, idem: (rows.pop(), rows[2].update(did="不照做"), rows.append(_void_row(rows, idem))), "同一批里的 did 不一致"),
}


def _void_row(rows, bid):
    return {"schema": 1, "kind": "void", "key": f"void:{bid}", "batch_id": bid, "reason": "incomplete_batch", "recorded_at": rows[-1]["recorded_at"]}


@pytest.mark.parametrize("name", sorted(VOID_TAMPER))
def test_w16_verify_checks_void_events(led, name):
    led.seen(CARD)
    idem = secrets.token_hex(16)
    led.act(CARD, idem=idem)
    rows = led.chain().read()                                                            # 回执 + 完整的 3 条批
    mutate, expect = VOID_TAMPER[name]
    mutate(rows, idem)
    rewrite(led.chain(), rows, rehash=True)
    v = led.verify()
    assert not v["ok"] and any(expect in e for e in v["errors"]), (name, v["errors"])


def test_w16_void_via_cli_and_not_via_gateway_kinds(cli_env, capsys, monkeypatch):
    led = cli_env
    idem, _rows = half_batch(led)
    assert cli(["verify"]) == 4
    assert cli(["void-batch", "--uid", "u01", "--batch", "0" * 32]) == 2 and cli(["void-batch", "--uid", "nope", "--batch", idem]) == 2
    assert cli(["void-batch", "--uid", "u01", "--batch", idem]) == 0
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["batch_id"] == idem and out["chain"] == "users/u01"
    assert cli(["verify"]) == 0 and cli(["void-batch", "--uid", "u01", "--batch", idem]) == 2
    text = (REPO / "quantmind/v2/mobile_gw/app.py").read_text(encoding="utf-8")
    assert "write_void" not in text and '"void"' not in text                             # 网关没有作废的入口（W16.1 第 4 条）


def test_w16_same_instant_for_the_whole_batch(led):
    ticks = iter([datetime(2026, 11, 9, 6, 59, 59, tzinfo=UTC) + timedelta(seconds=k) for k in range(50)])      # 北京 14:59:59 起，每问一次走一秒
    m, v = led.rows()
    recs, _ = us.write_action(led.root, "u01", led.cal, idem=secrets.token_hex(16), item_id=CARD, view_ref={"ref_kind": "freeze", "ref": led.ref()},
                              did="照做", client="a1", main_rows=m, view_rows=v, clock=lambda: next(ticks))
    assert len({r["recorded_at"] for r in recs}) == 1 and {r["late"] for r in recs} == {False}       # 截止不会落在一批中间
    assert "recorded_at" in us.BATCH_SAME and "late" in us.BATCH_SAME
    rows = led.chain().read()
    rows[-1]["late"] = True
    rewrite(led.chain(), rows, rehash=True)
    assert any("同一批里的 late 不一致" in e for e in led.verify()["errors"])


def test_append_does_not_hold_the_whole_chain_in_memory(led, monkeypatch):
    """BL-5：追加只扫最后一行和唯一键，不再调用把整条链解析成对象的 _read。"""
    called = []
    monkeypatch.setattr(Chain, "_read", lambda self: called.append(1) or [])
    led.now[0] = T1
    led.main.append({"kind": "drift", "key": "drift:x", "decision_date": D, "section": "veto", "note": "n", "old_sha256": "a" * 64, "new_sha256": "b" * 64})
    with pytest.raises(DuplicateKeyError):
        led.main.append({"kind": "drift", "key": "drift:x", "decision_date": D, "section": "veto"})
    with pytest.raises(DuplicateKeyError):
        led.main.append(freeze(led.cal, D, "premarket", []))
    assert called == []
    monkeypatch.undo()
    rows = led.main.read()
    assert [r["seq"] for r in rows] == [1, 2, 3, 4] and led.main.verify(led.cal)["ok"]


# ============================================================================ APP-B4：P2 按用户算（增补 W10、W17）
SELL = [f"{D}:paper_orders:{600000 + k:06d}.SH:sell" for k in range(64)]


def _scored_ledger(root: Path, cal: Calendar) -> Led:
    """主链：64 条卖出类委托，三个持有期都打过分。ex_pool 第 k 条是 k/1000。"""
    led = Led.__new__(Led)
    led.root, led.cal, led.now = root, cal, [T0]
    led.main = Chain(root, clock=lambda: led.now[0])
    led.views = Chain(root / "views", clock=lambda: led.now[0])
    led.main.append(freeze(cal, D, "paper_orders", [make_item(D, "paper_orders", f"{600000 + k:06d}.SH", "sell", "sell", "sell", name=f"股{k}") for k in range(64)]))
    led.views.append({"kind": "view", "key": f"view:diagnosis:{D}:{DIGEST}", "page": "diagnosis", "decision_date": D, "digest": DIGEST})
    for h in (1, 5, 20):
        led.main.append({"kind": "score", "key": f"score:{D}:paper_orders:{h}", "decision_date": D, "section": "paper_orders", "h": h,
                         "exit_date": cal.nth_after(D, h), "rule": "dl-score-v1",
                         "rows": [{"item_id": SELL[k], "status": "ok", "ret": 0.0, "ex_hs300": k / 1000, "ex_pool": k / 1000, "ex_industry": None, "mae": 0.01,
                                   "industry": None, "note": None} for k in range(64)]})
    led.now[0] = T1
    return led


def _old_report_module():
    src = subprocess.run(["git", "-C", str(REPO), "show", "6851bf3:quantmind/v2/decision_ledger/report.py"], capture_output=True, text=True, check=True).stdout
    assert "metrics_with_users" not in src
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("old_report", loader=None))
    exec(compile(src, "old_report.py", "exec"), mod.__dict__)                          # noqa: S102  仓库自己的历史版本
    return mod


def _main_act(led, item, did):
    return led.main.append({"kind": "user_action", "item_id": item, "decision_date": D, "did": did, "falsify": None, "fraction": None, "note": None,
                            "act_deadline": "2026-11-09T15:00:00.000000+08:00"})


def test_report_without_user_chains_is_identical_to_before(tmp_path, cal):
    """增补 W17.3：没有 users/ 时，新旧 report 对同一条主链的输出逐字相同。"""
    old = _old_report_module()
    led = _scored_ledger(tmp_path / "led", cal)
    for k in range(40):
        _main_act(led, SELL[k], "照做" if k < 32 else "不照做")
    led.now[0] = datetime(2026, 11, 9, 8, 0, tzinfo=UTC)
    _main_act(led, SELL[50], "照做")                                                   # late
    rows, views = led.rows()
    for inc in (False, True):
        new = rp.metrics_with_users(rows, views, cal, led.root, include_backfilled=inc)
        assert new == old.metrics(rows, cal, include_backfilled=inc) == rp.metrics(rows, cal, include_backfilled=inc)
        assert "by_user" not in new and "user_chains" not in new
    assert json.dumps(new, ensure_ascii=False, sort_keys=True) == json.dumps(old.metrics(rows, cal, include_backfilled=True), ensure_ascii=False, sort_keys=True)
    assert new["primary"]["5"]["P2_followed_diff"]["counts"]["照做"] == 32 and new["primary"]["5"]["P2_followed_diff"]["pool"]["followed"]["n"] == 32


def test_report_p2_per_user_counts_each_action_once(tmp_path, cal):
    led = _scored_ledger(tmp_path / "led", cal)
    for k in range(0, 34):
        _main_act(led, SELL[k], "不照做")                                              # 切换之前：写在主链里
    led.now[0] = T1 + timedelta(minutes=10)                                             # 切换之后：写在站长自己的链里
    for k in range(30, 64):
        led.act(SELL[k], did="照做")                                                    # 30 到 33 这四条两处都有：只算一次，取后写的那条
    led.now[0] = T1 + timedelta(minutes=20)
    for k in range(0, 10):
        led.act(SELL[k], uid="u02", did="照做")                                         # 成员的动作不进站长的格子
    led.act(PV, uid="u01", view_ref={"ref_kind": "view", "ref": DIGEST[:16]})           # pv: 动作只计数，不进 P2
    rows, views = led.rows()
    res = rp.metrics_with_users(rows, views, cal, led.root)
    p2 = res["primary"]["5"]["P2_followed_diff"]
    assert p2["counts"] == {"照做": 34, "不照做": 30, "部分照做": 0, "late": 0, "冲突": 0, "未记录": 0}       # 64 条，一条不重、一条不漏
    assert res["counts"]["user_action"] == {"照做": 34, "不照做": 30}
    fol, nf = [k / 1000 for k in range(30, 64)], [k / 1000 for k in range(0, 30)]
    assert p2["pool"]["followed"]["n"] == 34 and p2["pool"]["not_followed"]["n"] == 30
    assert p2["pool"]["diff"] == round(round(sum(fol) / 34, 6) - round(sum(nf) / 30, 6), 6)                  # 手算
    assert res["by_user"]["u01"]["P2_followed_diff"]["5"] == p2 and res["by_user"]["u01"]["n_pv_actions"] == 1
    u2 = res["by_user"]["u02"]
    assert u2["P2_followed_diff"]["5"]["counts"] == {"照做": 10, "不照做": 0, "部分照做": 0, "late": 0, "冲突": 0, "未记录": 54}
    assert u2["user_action"] == {"照做": 10, "未记录": 54} and u2["P2_followed_diff"]["5"]["pool"]["diff"] is None      # 各算各的门槛
    assert res["user_chains"] == {"u01": {"n": 35, "verify_ok": True}, "u02": {"n": 10, "verify_ok": True}}
    assert rp.NO_CROSS_USER in res["notes"]
    flat = json.dumps(res, ensure_ascii=False)
    assert '"照做": 44' not in flat and "all_users" not in flat and "total" not in res["by_user"]                   # 没有任何跨用户的合计
    base = rp.metrics(rows, cal)                                                                                    # P1、S1、S2 与用户无关，只有一份
    for h in ("1", "5", "20"):
        assert res["primary"][h]["P1_sell_excess"] == base["primary"][h]["P1_sell_excess"] and res["secondary"][h] == base["secondary"][h]
    assert base["primary"]["5"]["P2_followed_diff"]["counts"]["不照做"] == 34                                          # 只读主链的旧读法会漏掉切换之后的


def test_report_voided_batch_and_failed_chain(tmp_path, cal):
    led = _scored_ledger(tmp_path / "led", cal)
    idem = secrets.token_hex(16)
    led.act(CARD, idem=idem, did="照做")                                               # 一批 64 条
    urows = led.chain().read()
    rewrite(led.chain(), urows[:40], rehash=True)                                       # 只剩 40 条：不完整的批
    rows, views = led.rows()
    res = rp.metrics_with_users(rows, views, cal, led.root)
    assert res["by_user"]["u01"] == {"verify_ok": False, "reason": rp.P2_NOT_COMPUTED, "n_events": 40}              # 校验不过：这个人的 P2 不出
    assert res["primary"]["5"]["P2_followed_diff"] == {"status": "not_computed", "reason": rp.P2_NOT_COMPUTED}
    assert res["counts"]["user_action"] == {"status": "not_computed", "reason": rp.P2_NOT_COMPUTED}
    assert res["primary"]["5"]["P1_sell_excess"] == rp.metrics(rows, cal)["primary"]["5"]["P1_sell_excess"]         # P1 照出
    led.act(SELL[0], uid="u02", did="不照做")
    res = rp.metrics_with_users(rows, views, cal, led.root)
    assert res["by_user"]["u02"]["verify_ok"] is True and res["by_user"]["u02"]["user_action"]["不照做"] == 1       # 别人不受影响
    led.now[0] = T1 + timedelta(minutes=30)
    us.write_void(led.root, "u01", idem, clock=lambda: led.now[0])
    res = rp.metrics_with_users(rows, views, cal, led.root)
    u1 = res["by_user"]["u01"]
    assert u1["verify_ok"] is True and u1["n_void"] == 1 and u1["user_action"] == {"未记录": 64}                    # 作废的批不算数
    assert res["primary"]["5"]["P2_followed_diff"]["counts"]["照做"] == 0
    led.act(SELL[3], did="照做")                                                       # 作废之后重新记的算数
    assert rp.metrics_with_users(rows, views, cal, led.root)["counts"]["user_action"] == {"照做": 1, "未记录": 63}


def test_report_cli_reads_user_chains_regardless_of_the_switch(tmp_path, cal, monkeypatch, capsys):
    led = _scored_ledger(tmp_path / "led", cal)
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(led.root))
    monkeypatch.setattr(Calendar, "load", classmethod(lambda c, lake=None: Calendar(DAYS)))
    _main_act(led, SELL[0], "不照做")
    assert cli(["report"]) == 0
    out = capsys.readouterr().out.splitlines()
    first = json.loads(Path(out[-1]).read_text(encoding="utf-8"))
    assert "by_user" not in first and first["counts"]["user_action"] == {"不照做": 1, "未记录": 63}
    led.now[0] = T1 + timedelta(minutes=5)
    led.act(SELL[0], did="照做")
    led.act(SELL[1], did="照做")
    assert us.enabled() is False and cli(["report"]) == 0                                # 开关关着：照样把用户链读出来（W17.6）
    out = capsys.readouterr().out.splitlines()
    assert json.loads(out[-2]) == {**first["counts"], "user_action": {"照做": 2, "未记录": 62}}
    second = json.loads(Path(out[-1]).read_text(encoding="utf-8"))
    assert second["by_user"]["u01"]["user_action"] == {"照做": 2, "未记录": 62} and "views" in second


# ============================================================================ APP-B4：更早的冻结（主控裁决 D5）
def test_ready_check_picks_friday_on_saturday_and_needs_done(tmp_path, cal):
    from quantmind.v2.decision_ledger import ready
    log = tmp_path / "cron.log"
    log.write_text("2026-11-13 00:30:05 END=2026-11-12 LAST=2026-11-11 open=1\n2026-11-13 03:10:00 done 2026-11-12\n"
                   "2026-11-14 00:30:19 END=2026-11-13 LAST=2026-11-12 open=1\n2026-11-14 00:39:59 FAILED 2026-11-13 (see x)\n"
                   "2026-11-14 02:00:00 HELD 2026-11-13 (line A finished)\n2026-11-14 02:10:00 HELD 2026-11-13\n2026-11-14 02:11:00 FAILED 2026-11-13\n"
                   "2026-11-14 02:12:00 STALE 2026-11-13\nnot a timestamp done 2026-11-13\n")
    sat = datetime(2026, 11, 13, 21, 30, tzinfo=UTC)                                    # 悉尼周六 08:30 = 北京周六 05:30
    r = ready.check(sat, cal, log)
    assert r["decision_date"] == "2026-11-13" and r["production_done"] is False          # 周六冻结的是周五；FAILED、HELD 都不算完成
    assert r["result_visible_at"] == "2026-11-16T09:25:00.000000+08:00"
    with open(log, "a") as f:
        f.write("2026-11-14 03:54:28 done 2026-11-13\n")
    assert ready.check(sat, cal, log)["production_done"] is True
    assert ready.check(datetime(2026, 11, 14, 21, 30, tzinfo=UTC), cal, log) == ready.check(sat, cal, log) | {"now": "2026-11-15T05:30:00.000000+08:00"}      # 周日早上也还是周五
    mon = datetime(2026, 11, 15, 21, 30, tzinfo=UTC)                                    # 悉尼周一 08:30 = 北京周一 05:30：还没开盘，仍是周五
    assert ready.check(mon, cal, log)["decision_date"] == "2026-11-13"
    tue = datetime(2026, 11, 16, 21, 30, tzinfo=UTC)                                    # 悉尼周二 08:30：该冻结周一，周一的生产还没 done
    r = ready.check(tue, cal, log)
    assert r["decision_date"] == "2026-11-16" and r["production_done"] is False
    assert ready.done_days(log) == {"2026-11-12", "2026-11-13"}
    assert ready.main(["--log", str(tmp_path / "nope.log")]) == 2


def test_early_script_starts_nothing_when_production_is_not_done(tmp_path):
    script = REPO / "scripts/v2/decision_ledger_early.sh"
    assert subprocess.run(["bash", "-n", str(script)], check=False).returncode == 0
    daily = tmp_path / "daily.sh"
    daily.write_text("#!/bin/bash\necho ran > \"$MARK\"\nexit 3\n")
    for rc, started, want in ((3, False, 0), (0, True, 3), (2, False, 2)):
        py = tmp_path / f"py{rc}"
        py.write_text(f"#!/bin/bash\necho '{{\"decision_date\": \"2026-11-13\"}}'\nexit {rc}\n")
        py.chmod(0o755)
        mark = tmp_path / f"mark{rc}"
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "QM_PY": str(py), "QM_DL_DAILY": str(daily), "QM_CRON_LOG": str(tmp_path / "cron.log"),
               "MARK": str(mark)}
        r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, check=False)
        assert r.returncode == want and mark.exists() is started, (rc, r.stdout, r.stderr)
        if rc == 3:
            assert "no unit started" in r.stdout
    text = "\n".join(x for x in script.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("#"))
    for bad in ("crontab", "systemctl", "run_unit", "flock", "rm ", "kill"):
        assert bad not in text, bad                                                     # 它自己不起单元、不拿锁；这些都在每日脚本里


# ============================================================================ Judge B3 的条件（D1 事后改动 18、增补 W18）
SEPS = [" ", " ", "\u0085"]
ODD = "量价背离 等回踩 再看\u0085完"


# ---------------------------------------------------------------------------- BL-6：行分隔符
def test_bl6_canonical_escapes_line_separators_and_nothing_else(tmp_path, cal):
    old = _old_chain_module()
    for r in _main_chain_with_everything(tmp_path / "led", cal).read():                  # 不带这三个字符：与旧写法逐字节相同
        assert canonical(r) == old.canonical(r) == json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    rec = {"a": ODD, "中文": "不转义", "nested": [{"k ": "v"}], "tab": "a\tb\nc\r"}
    s = canonical(rec)
    assert not any(c in s for c in SEPS) and s.count("\\u2028") == 2 and s.count("\\u2029") == 1 and s.count("\\u0085") == 1 and "中文" in s
    assert json.loads(s) == rec and len(s.splitlines()) == 1 and len(old.canonical(rec).splitlines()) == 5
    assert [chr(c) for c in LINE_SEPARATORS] == SEPS
    assert record_hash(GENESIS, rec) != old.record_hash(GENESIS, rec)                     # 带这三个字符的事件，新旧哈希不同（事后改动 18.2 第 1 条）
    plain = {"a": "没有这些字符", "n": 1.5}
    assert record_hash(GENESIS, plain) == old.record_hash(GENESIS, plain)


def _freeze_with_odd_text(mod, root: Path, cal, more: bool = True):
    now = [T0]
    ch = mod.Chain(root, clock=lambda: now[0])
    ch.append(freeze(cal, D, "brain", [make_item(D, "brain", "600000.SH", "caution", "risk", "none", name="浦发银行", rationale=ODD)]))
    if more:
        ch.append(freeze(cal, D, "premarket", [make_item(D, "premarket", "600109.SH", "candidate", "buy", "none")]))
    return ch


def test_bl6_freeze_content_with_line_separators_is_written_read_and_verified(tmp_path, cal):
    """冻结路径：模型写的理由里带这三个字符。旧写法写得进，之后 verify 一直失败；新写法写得进、读得回、校验通过。"""
    old = _old_chain_module()
    bad = _freeze_with_odd_text(old, tmp_path / "old", cal, more=False)
    v = bad.verify(cal)
    assert not v["ok"] and "不是合法 JSON" in v["errors"][0]                              # 这就是 BL-6
    with pytest.raises(json.JSONDecodeError):
        bad.append(freeze(cal, D, "premarket", []))                                      # 旧写法下这条链从此也写不进去
    ch = _freeze_with_odd_text(chain_mod, tmp_path / "new", cal)
    raw = ch.path.read_bytes()
    assert raw.count(b"\n") == 2 and len(raw.decode("utf-8").splitlines()) == 2 and not any(c.encode("utf-8") in raw for c in SEPS)
    rows = ch.read()
    assert len(rows) == 2 and rows[0]["items"][0]["rationale"] == ODD                    # 读回来是同一段文字
    v = ch.verify(cal)
    assert v["ok"] and v["n"] == 2 and v["errors"] == [] and v["head"] == rows[-1]["hash"]
    prev = GENESIS
    for line in raw.split(b"\n")[:-1]:                                                   # 在原始字节上复核哈希的那条路也对得上
        prev = line_hash_ok(prev, line)
        assert prev is not None
    assert prev == rows[-1]["hash"]
    ch.append({"kind": "drift", "key": f"drift:{D}:brain:1", "decision_date": D, "section": "brain", "note": f"又变了{SEPS[0]}一次",
               "old_sha256": "a" * 64, "new_sha256": "b" * 64})                         # 之后还能接着写
    assert ch.verify(cal)["ok"] and ch.read()[-1]["note"] == f"又变了{SEPS[0]}一次"


def test_bl6_reading_splits_on_newline_only(tmp_path, cal):
    """假如链上有旧写法写下的这种行（现在没有）：读得回来，不再报“不是合法 JSON”；它的哈希是按旧原文算的，校验如实报对不上。"""
    old = _old_chain_module()
    _freeze_with_odd_text(old, tmp_path / "led", cal, more=False)
    new = Chain(tmp_path / "led")
    rows = new.read()
    assert len(rows) == 1 and rows[0]["items"][0]["rationale"] == ODD
    v = new.verify(cal)
    assert not v["ok"] and v["n"] == 1 and any("内容与 hash 不符" in e for e in v["errors"]) and not any("JSON" in e for e in v["errors"])


@pytest.mark.parametrize("sep", SEPS)
def test_bl6_user_text_with_line_separators_is_refused(led, sep):
    with pytest.raises(PrivacyError):
        assert_user_text(f"看好{sep}再等等")
    assert_user_text("看好\n再等等\t不急")                                               # 普通换行、制表符由 JSON 自己转义，不受影响
    for kw in ({"note": f"看好{sep}再等等"}, {"falsify": f"跌破{sep}20 日线"}):
        with pytest.raises(PrivacyError):
            led.act(PO[0], **kw)
    assert not led.chain().path.exists()


def test_bl6_cli_refuses_line_separators_in_both_modes(cli_env, monkeypatch):
    led = cli_env
    n = len(led.main.read())
    assert cli(["act", "--item", PO[0], "--did", "照做", "--note", f"看好{SEPS[0]}再等等"]) == 2
    monkeypatch.setenv("QM_DECISION_USER_CHAIN", "1")
    assert cli(["act", "--item", PO[0], "--did", "照做", "--falsify", f"跌破{SEPS[2]}20 日线"]) == 2
    assert len(led.main.read()) == n and not led.chain().path.exists() and cli(["verify"]) == 0


# ---------------------------------------------------------------------------- W18.3：没有给用户看过的冻结事件
def _hide(led: Led, section: str) -> str:
    """把主链里这一段的冻结事件改成没有给用户看过（整条链重算哈希）。返回它新的 ref。"""
    rewrite(led.main, [{**r, "shown_to_user": False} if r.get("section") == section and r.get("decision_date") == D else r for r in led.main.read()])
    assert led.main.verify(led.cal)["ok"]
    return led.ref(section)


def test_w18_3_not_shown_freeze_events_cannot_be_acknowledged_or_recorded(led):
    led.seen(PM, ref=led.ref("premarket"))
    led.act(PM, section="premarket")
    assert led.verify()["ok"]
    ref = _hide(led, "premarket")
    rows = led.chain().read()
    rows[0].update(ref=ref, key=f"seen:freeze:{ref}:{PM}")                               # 用户链上的两条改成指向这条没给人看过的事件
    rows[1]["view_ref"] = {"ref_kind": "freeze", "ref": ref}
    rewrite(led.chain(), rows)
    v = led.verify()
    assert not v["ok"] and len(v["errors"]) == 2 and "回执指向的版本在账本里找不到" in v["errors"][0] and "动作的所见版本在账本里找不到" in v["errors"][1]
    for f in (lambda: led.seen(PM, ref=ref, client="a2"), lambda: led.act(PM, section="premarket")):
        with pytest.raises(us.RefusedError) as ex:
            f()
        assert ex.value.code == "version"
    assert len(led.chain().read()) == 2                                                  # 被拒的两次什么都没写
    rewrite(led.main, [{k: x for k, x in r.items() if k != "shown_to_user"} for r in led.main.read()])
    rec, first = led.seen(PM, ref=led.ref("premarket"), client="a3")                     # 老事件没有这个字段：不算“没给人看过”
    assert first and rec["item_id"] == PM


def test_w18_3_cli_without_view_ref_is_not_affected(cli_env, monkeypatch):
    led = cli_env
    _hide(led, "premarket")
    monkeypatch.setenv("QM_DECISION_USER_CHAIN", "1")
    assert cli(["act", "--item", PM, "--did", "照做"]) == 0                               # 命令行没有所见版本（W10），与原来相同
    assert led.chain().read()[-1]["item_id"] == PM and led.verify()["ok"]


# ---------------------------------------------------------------------------- W18.1：尾部半行
def torn_tail(led: Led) -> tuple[str, bytes, bytes]:
    """整批写到一半断电：回执和前两条完整，第三条只有一截，链头还停在这一批之前。返回 (批号, 完整的部分, 那一截)。"""
    led.seen(CARD)
    head = led.chain().head_path.read_bytes()
    idem = secrets.token_hex(16)
    led.act(CARD, idem=idem)
    p = led.chain().path
    raw = p.read_bytes()
    cut = raw.rstrip(b"\n").rfind(b"\n") + 1
    keep, tail = raw[:cut], raw[cut:cut + 80]
    os.chmod(p, 0o644)
    p.write_bytes(keep + tail)
    led.chain().head_path.write_bytes(head)
    return idem, keep, tail


def test_w18_1_repair_tail_isolates_the_torn_half_line(led):
    idem, keep, tail = torn_tail(led)
    assert not led.verify()["ok"]
    with pytest.raises(json.JSONDecodeError):
        us.write_void(led.root, "u01", idem)                                             # 链读不出来：作废也写不进去（Judge W-R1 的 a）
    with pytest.raises(json.JSONDecodeError):
        led.act(PO[0])
    led.now[0] = T1 + timedelta(minutes=5)
    e = us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    td = us.torn_dir(led.root, "u01")
    assert e == {"phase": "done", "at": iso(led.now[0]), "intent_at": iso(led.now[0]), "mode": "moved", "offset": len(keep), "bytes": len(tail),
                 "sha256": hashlib.sha256(tail).hexdigest(), "lines_before": 3, "file": f"20261106T180500Z-{len(keep)}.bin"}
    assert (td / e["file"]).read_bytes() == tail and led.chain().path.read_bytes() == keep                 # 搬出去的字节一个不差；链截到最后一个换行符
    log = us.torn_log(led.root, "u01")                                                 # 登记先行：一行 intent，一行 done（W19.1）
    assert [x["phase"] for x in log] == ["intent", "done"] and log[1] == e and us.open_repairs(log) == []
    assert {k: log[0][k] for k in ("mode", "offset", "bytes", "sha256", "lines_before", "file")} == {k: e[k] for k in ("mode", "offset", "bytes", "sha256", "lines_before", "file")}
    assert sorted(x.name for x in td.iterdir()) == [e["file"], "log.jsonl"]
    assert led.chain().path.stat().st_mode & 0o777 == 0o444
    v = led.verify()
    assert not v["ok"] and v["n"] == 3 and any("应有 3 条" in x for x in v["errors"]) and v["n_tail_repairs"] == 1     # 读得出来了；留着一个不完整的批
    assert us.incomplete(led.chain().read()) == [idem]
    us.write_void(led.root, "u01", idem, clock=lambda: led.now[0])                       # 第二步：作废（W16.1）
    assert led.verify()["ok"] and us.incomplete(led.chain().read()) == []
    recs, _ = led.act(CARD)
    assert len(recs) == 3 and led.verify()["ok"] and led.verify()["n_tail_repairs"] == 1
    with pytest.raises(us.RefusedError) as ex:
        us.repair_tail(led.root, "u01")                                                  # 没有半行了：拒绝
    assert ex.value.code == "tail" and (td / e["file"]).read_bytes() == tail and len(us.torn_log(led.root, "u01")) == 2


@pytest.mark.parametrize("case", ["完整的最后一行", "中间一行读不出来", "中间一行哈希对不上", "链头超前", "链头对不上", "没有链头", "没有这条链", "链文件是符号链接"])
def test_w18_1_repair_tail_refuses_everything_else_and_touches_nothing(led, tmp_path, case):
    _idem, keep, tail = torn_tail(led)
    p, hp = led.chain().path, led.chain().head_path
    uid, code = "u01", "chain"
    if case == "完整的最后一行":
        p.write_bytes(keep)
        code = "tail"
    elif case == "中间一行读不出来":
        p.write_bytes(keep.replace(b'"kind":"user_action"', b'"kind":"user_action', 1) + tail)
    elif case == "中间一行哈希对不上":
        p.write_bytes(keep.replace("照做".encode(), "不照做".encode(), 1) + tail)
    elif case == "链头超前":
        hp.write_text(json.dumps({"seq": 4, "hash": "0" * 64, "recorded_at": iso(T1)}))
    elif case == "链头对不上":
        hp.write_text(json.dumps({"seq": 1, "hash": "0" * 64, "recorded_at": iso(T1)}))
    elif case == "没有链头":
        hp.unlink()
    elif case == "没有这条链":
        uid, code = "u09", "version"
    elif case == "链文件是符号链接":
        real = tmp_path / "real.jsonl"
        real.write_bytes(p.read_bytes())
        p.unlink()
        p.symlink_to(real)
    before = (p.read_bytes(), hp.read_bytes() if hp.exists() else None)
    with pytest.raises(us.RefusedError) as ex:
        us.repair_tail(led.root, uid)
    assert ex.value.code == code, str(ex.value)
    assert (p.read_bytes(), hp.read_bytes() if hp.exists() else None) == before
    assert not us.torn_dir(led.root, "u01").exists() and not us.torn_dir(led.root, uid).exists()


def test_w18_1_complete_last_line_without_newline_only_gets_the_newline(led):
    led.seen(CARD)
    led.act(CARD)
    p = led.chain().path
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    p.write_bytes(raw[:-1])
    e = us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    last = raw[:-1].rsplit(b"\n", 1)[1]
    assert (e["mode"], e["file"], e["bytes"], e["lines_before"], e["sha256"]) == ("newline", None, len(last), 3, hashlib.sha256(last).hexdigest())
    assert p.read_bytes() == raw and [x.name for x in us.torn_dir(led.root, "u01").iterdir()] == ["log.jsonl"]      # 只补不搬
    v = led.verify()
    assert v["ok"] and v["n"] == 4 and v["n_tail_repairs"] == 1


def test_w18_1_repair_tail_via_cli_and_not_via_gateway(cli_env, capsys):
    led = cli_env
    idem, _keep, _tail = torn_tail(led)
    assert cli(["verify"]) == 4 and cli(["void-batch", "--uid", "u01", "--batch", idem]) == 2
    assert cli(["repair-tail", "--uid", "nope"]) == 2 and cli(["repair-tail", "--uid", "u09"]) == 2
    capsys.readouterr()
    assert cli(["repair-tail", "--uid", "u01"]) == 0
    io = capsys.readouterr()
    out = json.loads(io.out.splitlines()[-1])
    assert out["mode"] == "moved" and out["incomplete_batches"] == [idem] and out["chain"] == "users/u01" and "void-batch" in io.err and "事后改动" in io.err
    assert cli(["repair-tail", "--uid", "u01"]) == 2
    assert cli(["void-batch", "--uid", "u01", "--batch", idem]) == 0 and cli(["verify"]) == 0
    text = (REPO / "quantmind/v2/mobile_gw/app.py").read_text(encoding="utf-8")
    assert "repair_tail" not in text and "torn_" not in text                             # 网关没有这个入口（W18.1 第 1 条）


# ---------------------------------------------------------------------------- W18.2：重放不完整的批、已作废的批
def test_w18_2_replay_of_an_incomplete_or_voided_batch_is_refused(led):
    idem, rows = half_batch(led)
    with pytest.raises(us.RefusedError) as ex:
        led.act(CARD, idem=idem)
    assert ex.value.code == "incomplete_batch" and len(led.chain().read()) == len(rows)
    us.write_void(led.root, "u01", idem, clock=lambda: led.now[0])
    with pytest.raises(us.RefusedError) as ex:
        led.act(CARD, idem=idem)
    assert ex.value.code == "voided" and len(led.chain().read()) == len(rows) + 1
    i2, i3 = secrets.token_hex(16), secrets.token_hex(16)
    a, r1 = led.act(CARD, idem=i2)
    b, r2 = led.act(CARD, idem=i2, did="不照做")                                         # 完整的批：照旧返回第一次的结果
    c, r3 = led.act(PO[0], idem=i3)
    d, r4 = led.act(PO[0], idem=i3)
    assert (r1, r2, r3, r4) == (False, True, False, True) and a == b and c == d and len(a) == 3 and led.verify()["ok"]
    assert us.incomplete(led.chain().read()) == []


# ---------------------------------------------------------------------------- Judge B3 5.3 节：每个条件单独守住
def _k15(rows, led):
    rows[8].update(decision_date=D0, act_deadline="2026-11-06T15:00:00.000000+08:00", late=True)        # 截止和 late 跟着改对，只剩决策日这一处


def _k17(rows, led):
    rows[0], rows[1] = rows[1], rows[0]
    rows[0]["seen_seq"] = 2                                                              # 指向的是同一张卡同一版本的回执，只是它排在动作后面


def _k18(rows, led):
    rows[0].update(item_id=PO[1], key=f"seen:freeze:{rows[0]['ref']}:{PO[1]}")           # 回执本身合法、更早、同一版本，只是别的条目的


def _k19(rows, led):
    ref = led.ref("premarket")
    rows[0].update(ref=ref, key=f"seen:freeze:{ref}:{PO[0]}")                            # 回执更早、同一个条目，版本是别的


SINGLE = {
    "K05 批内 seen_seq 不一致": (_set(5, seen_seq=None), ["同一批里的 seen_seq 不一致"]),
    "K15 动作的决策日与所见版本的不一致": (_k15, ["动作的决策日与所见版本的不一致"]),
    "K17 seen_seq 指向更晚的回执": (_k17, ["seen_seq 没有指向"]),
    "K18 seen_seq 指向同一版本里别的条目的回执": (_k18, ["seen_seq 没有指向"]),
    "K19 seen_seq 指向别的版本的回执": (_k19, ["回执指向的版本在账本里找不到", "seen_seq 没有指向"]),
}


@pytest.mark.parametrize("name", sorted(SINGLE))
def test_each_cross_chain_condition_is_caught_on_its_own(led, name):
    """每一种篡改只触发一个条件（K19 多一条回执自己的错，躲不开）。错误的条数也要对：多出来的说明篡改不干净，少了说明条件没守住。"""
    rows = healthy(led)
    mutate, expect = SINGLE[name]
    mutate(rows, led)
    rewrite(led.chain(), rows)
    v = led.verify()
    assert not v["ok"] and len(v["errors"]) == len(expect), (name, v["errors"])
    for x in expect:
        assert any(x in e for e in v["errors"]), (name, x, v["errors"])


def test_k22_view_ref_must_point_to_an_ok_freeze_event(led):
    m, v = led.rows()
    ref = led.ref()
    bad = [{**r, "status": "missing"} if str(r.get("hash", "")).startswith(ref) else r for r in m]
    for item in (PO[0], CARD):
        assert us.resolve(m, v, item, "freeze", ref)["decision_date"] == D
        with pytest.raises(us.RefusedError) as ex:
            us.resolve(bad, v, item, "freeze", ref)
        assert ex.value.code == "version"


def test_k24_pv_item_must_carry_the_digest_it_points_to(led):
    other = "ef" * 32
    led.views.append({"kind": "view", "key": f"view:diagnosis:{D0}:{other}", "page": "diagnosis", "decision_date": D0, "digest": other})
    m, v = led.rows()
    assert us.resolve(m, v, PV, "view", DIGEST[:16])["decision_date"] == D
    with pytest.raises(us.RefusedError) as ex:
        us.resolve(m, v, PV, "view", other[:16])                                         # 另一个确实存在的版本，但不是这一行自己的摘要
    assert ex.value.code == "version"
    with pytest.raises(us.RefusedError):
        led.seen(PV, ref=other[:16], kind="view")
    with pytest.raises(us.RefusedError):
        led.act(PV, view_ref={"ref_kind": "view", "ref": other[:16]})
    assert not led.chain().path.exists()



# ---------------------------------------------------------------------------- W19.1：repair-tail 两阶段，重跑幂等
class _PowerCut(BaseException):
    pass


def _cut_at(monkeypatch, point):
    def crash(p):
        if p == point:
            raise _PowerCut(p)
    monkeypatch.setattr(us, "_crash", crash)


@pytest.mark.parametrize("point", ["after_intent", "after_bin", "after_chain"])
def test_w19_1_repair_tail_is_idempotent_after_a_power_cut(led, monkeypatch, point):
    """在三个位置各断一次电，重跑一次：结果与一次做完相同。恰好一个 .bin、一对 intent 和 done、链的字节相同。"""
    idem, keep, tail = torn_tail(led)
    led.now[0] = T1 + timedelta(minutes=5)
    _cut_at(monkeypatch, point)
    with pytest.raises(_PowerCut):
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    td = us.torn_dir(led.root, "u01")
    log = us.torn_log(led.root, "u01")
    assert [x["phase"] for x in log] == ["intent"] and len(us.open_repairs(log)) == 1
    assert led.chain().path.read_bytes() == (keep if point == "after_chain" else keep + tail)
    assert sorted(x.name for x in td.iterdir() if x.suffix == ".bin") == ([] if point == "after_intent" else [log[0]["file"]])
    monkeypatch.setattr(us, "_crash", lambda p: None)
    led.now[0] = T1 + timedelta(minutes=9)                                               # 重跑在几分钟之后
    e = us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    log = us.torn_log(led.root, "u01")
    assert [x["phase"] for x in log] == ["intent", "done"] and us.open_repairs(log) == [] and log[1] == e
    assert e["file"] == log[0]["file"] == f"20261106T180500Z-{len(keep)}.bin" and e["intent_at"] == log[0]["at"] and e["at"] == iso(led.now[0])
    assert sorted(x.name for x in td.iterdir()) == [e["file"], "log.jsonl"] and (td / e["file"]).read_bytes() == tail      # 没有第二份，也没有临时文件
    assert led.chain().path.read_bytes() == keep and led.chain().path.stat().st_mode & 0o777 == 0o444
    v = led.verify()
    assert (v["n_tail_repairs"], v["n_tail_repairs_unfinished"]) == (1, 0) and us.incomplete(led.chain().read()) == [idem]
    with pytest.raises(us.RefusedError) as ex:
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])                        # 第三次：没有要修的
    assert ex.value.code == "tail" and len(us.torn_log(led.root, "u01")) == 2


def test_w19_1_newline_only_repair_is_idempotent_too(led, monkeypatch):
    led.seen(CARD)
    led.act(CARD)
    p = led.chain().path
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    p.write_bytes(raw[:-1])
    _cut_at(monkeypatch, "after_chain")
    with pytest.raises(_PowerCut):
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert p.read_bytes() == raw and [x["phase"] for x in us.torn_log(led.root, "u01")] == ["intent"]
    assert led.verify()["n_tail_repairs_unfinished"] == 1 and led.verify()["ok"]         # 没做完的那一次看得见，不拿它判对错
    monkeypatch.setattr(us, "_crash", lambda p: None)
    e = us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert e["phase"] == "done" and e["mode"] == "newline" and p.read_bytes() == raw
    assert [x["phase"] for x in us.torn_log(led.root, "u01")] == ["intent", "done"] and [x.name for x in us.torn_dir(led.root, "u01").iterdir()] == ["log.jsonl"]
    v = led.verify()
    assert v["ok"] and (v["n_tail_repairs"], v["n_tail_repairs_unfinished"]) == (1, 0)


def test_w19_1_newline_only_repair_survives_a_cut_right_after_the_intent(led, monkeypatch):
    """补换行符的情形，断在登记之后、补换行符之前（W19.1 测试计划的第一个位置）：重跑与一次做完相同。"""
    led.seen(CARD)
    led.act(CARD)
    p = led.chain().path
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    p.write_bytes(raw[:-1])
    _cut_at(monkeypatch, "after_intent")
    with pytest.raises(_PowerCut):
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert p.read_bytes() == raw[:-1] and [x["phase"] for x in us.torn_log(led.root, "u01")] == ["intent"]
    monkeypatch.setattr(us, "_crash", lambda p: None)
    e = us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert e["phase"] == "done" and e["mode"] == "newline" and p.read_bytes() == raw
    assert [x["phase"] for x in us.torn_log(led.root, "u01")] == ["intent", "done"]
    assert [x.name for x in us.torn_dir(led.root, "u01").iterdir()] == ["log.jsonl"]


def test_w19_1_a_torn_line_in_the_registration_log_does_not_swallow_the_next_entry(led, monkeypatch):
    """写登记时断电，登记文件最后是半行：重跑时新的 intent 单独成行、读得出来；半行原样留着；仍然恰好一个 .bin。"""
    _idem, keep, tail = torn_tail(led)
    td = us.torn_dir(led.root, "u01")
    td.mkdir()
    half = b'{"at": "2026-11-06T18:05:00'
    (td / "log.jsonl").write_bytes(half)
    e = us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    log_bytes = (td / "log.jsonl").read_bytes()
    assert log_bytes.startswith(half + b"\n")                                            # 半行留着，单独一行
    assert [x["phase"] for x in us.torn_log(led.root, "u01")] == ["intent", "done"] and e["phase"] == "done"
    assert sorted(x.name for x in td.iterdir() if x.suffix == ".bin") == [e["file"]] and led.chain().path.read_bytes() == keep
    v = led.verify()
    assert (v["n_tail_repairs"], v["n_tail_repairs_unfinished"]) == (1, 0)


def test_w19_1_a_read_only_half_temp_file_from_a_cut_does_not_block_the_rerun(led, monkeypatch):
    """断在临时文件写好、还没改名的时候：留下一个只读的临时文件。重跑换一个临时文件名接着做；旧的留着，不删。"""
    _idem, keep, tail = torn_tail(led)
    real_link = os.link

    def cut_link(src, dst):
        raise _PowerCut("link")
    monkeypatch.setattr(us.os, "link", cut_link)
    with pytest.raises(_PowerCut):
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    td = us.torn_dir(led.root, "u01")
    left = [x for x in td.iterdir() if x.name.endswith(".tmp")]
    assert len(left) == 1 and left[0].stat().st_mode & 0o777 == 0o444
    monkeypatch.setattr(us.os, "link", real_link)
    e = us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert e["phase"] == "done" and (td / e["file"]).read_bytes() == tail and led.chain().path.read_bytes() == keep
    assert sorted(x.name for x in td.iterdir() if x.suffix == ".bin") == [e["file"]] and left[0].exists()
    assert [x["phase"] for x in us.torn_log(led.root, "u01")] == ["intent", "done"]


@pytest.mark.parametrize("case", ["链又变了", "文件名被占", "链截好了但 bin 不见了", "两次没做完"])
def test_w19_1_an_open_intent_that_does_not_match_is_refused(led, monkeypatch, case):
    _idem, keep, tail = torn_tail(led)
    _cut_at(monkeypatch, "after_bin" if case in ("链截好了但 bin 不见了",) else "after_intent")
    with pytest.raises(_PowerCut):
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    monkeypatch.setattr(us, "_crash", lambda p: None)
    td, p = us.torn_dir(led.root, "u01"), led.chain().path
    it = us.torn_log(led.root, "u01")[0]
    os.chmod(p, 0o644)
    if case == "链又变了":
        p.write_bytes(keep + tail + b"x")                                                # 尾部不是登记里的那一截了
    elif case == "文件名被占":
        (td / it["file"]).write_bytes(b"other")
    elif case == "链截好了但 bin 不见了":
        (td / it["file"]).chmod(0o644)
        (td / it["file"]).rename(td / "moved-away.bin")
        p.write_bytes(keep)
    elif case == "两次没做完":
        us._log_append(td, it | {"offset": it["offset"] + 1})
    before = (p.read_bytes(), sorted(x.name for x in td.iterdir()), (td / "log.jsonl").read_bytes())
    with pytest.raises(us.RefusedError) as ex:
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert ex.value.code == "chain", str(ex.value)
    assert (p.read_bytes(), sorted(x.name for x in td.iterdir()), (td / "log.jsonl").read_bytes()) == before


# ============================================================================ APP-B6
def _drift(key):
    return {"kind": "drift", "key": key, "decision_date": D, "section": "veto", "old_sha256": "0", "new_sha256": "1"}


def _fd_path(fd: int) -> str:
    return os.readlink(f"/proc/self/fd/{fd}")


class _Durability:
    """记下 fsync、sync、改名的先后（Judge B4 的 C1、预登记 V15）。"""

    def __init__(self, monkeypatch):
        self.events: list = []
        real_fsync, real_replace, real_sync = os.fsync, os.replace, os.sync

        def fsync(fd):
            self.events.append(("fsync", _fd_path(fd)))
            return real_fsync(fd)

        def replace(a, b, *x, **k):
            self.events.append(("replace", str(b)))
            return real_replace(a, b, *x, **k)

        def sync():
            self.events.append(("sync", None))
            return real_sync()
        monkeypatch.setattr(chain_mod.os, "fsync", fsync)
        monkeypatch.setattr(chain_mod.os, "replace", replace)
        monkeypatch.setattr(chain_mod.os, "sync", sync)

    def index_replaced_at(self, ch) -> int:
        return max(i for i, e in enumerate(self.events) if e == ("replace", str(ch.index_meta)))


def test_c1_key_files_and_their_dirs_reach_disk_before_index_json(tmp_path, monkeypatch):
    clk = [datetime(2026, 11, 6, 12, 0, tzinfo=UTC)]
    ch = Chain(tmp_path / "led", clock=lambda: clk[0])
    ch.append(_drift("first"))                                           # 建好索引
    rec = _Durability(monkeypatch)
    clk[0] += timedelta(seconds=1)
    ch.append_many([_drift("k1"), _drift("k2")])
    cut = rec.index_replaced_at(ch)
    before = rec.events[:cut]
    for k in ("k1", "k2"):
        p = ch._key_path(k)
        assert ("fsync", str(p)) in before, k                            # 键文件本身
        assert ("fsync", str(p.parent)) in before, k                     # 它的目录项
    newdirs = {ch._key_path(k).parent for k in ("k1", "k2")}
    assert ("fsync", str(ch.index_dir)) in before or all(d.name in {ch._key_path("first").parent.name} for d in newdirs)
    assert ("fsync", str(ch.index_meta.with_suffix(".tmp"))) in before   # index.json 自己也先落盘再改名


def test_c1_a_rebuilt_index_is_synced_before_index_json(tmp_path, monkeypatch):
    clk = [datetime(2026, 11, 6, 12, 0, tzinfo=UTC)]
    ch = Chain(tmp_path / "led", clock=lambda: clk[0])
    ch.append_many([_drift("a"), _drift("b")])
    ch.index_meta.unlink()                                               # 下一次追加必然整个重建
    rec = _Durability(monkeypatch)
    clk[0] += timedelta(seconds=1)
    ch.append(_drift("c"))
    first_meta = min(i for i, e in enumerate(rec.events) if e == ("replace", str(ch.index_meta)))
    assert ("sync", None) in rec.events[:first_meta]
    with pytest.raises(DuplicateKeyError):
        ch.append(_drift("a"))
    assert ch.verify()["ok"]


def test_c1_power_loss_model_unsynced_key_files_cannot_hide_behind_a_new_index(tmp_path, monkeypatch):
    """断电模型：没有 fsync 过的键文件在“断电”后消失。只有键文件落盘之后 index.json 才可能是新的，所以重复键一定被拒。"""
    clk = [datetime(2026, 11, 6, 12, 0, tzinfo=UTC)]
    root = tmp_path / "led"
    ch = Chain(root, clock=lambda: clk[0])
    ch.append(_drift("first"))
    rec = _Durability(monkeypatch)
    clk[0] += timedelta(seconds=1)
    ch.append(_drift("k2"))
    synced = {p for e, p in rec.events if e == "fsync"} | ({str(x) for x in ch.index_dir.rglob("*")} if ("sync", None) in rec.events else set())
    meta_new = ("replace", str(ch.index_meta)) in rec.events
    for p in ch.index_dir.rglob("*"):
        if p.is_file() and str(p) not in synced:
            p.unlink()                                                   # “断电”：没落盘的键文件没了
    assert meta_new
    clk[0] += timedelta(seconds=1)
    with pytest.raises(DuplicateKeyError):
        Chain(root, clock=lambda: clk[0]).append(_drift("k2"))
    assert Chain(root).verify()["ok"]


def test_c3_a_complete_last_line_without_newline_is_not_appended_to(tmp_path):
    clk = [datetime(2026, 11, 6, 12, 0, tzinfo=UTC)]
    ch = Chain(tmp_path / "led", clock=lambda: clk[0])
    ch.append(_drift("a"))
    ch.append(_drift("b"))
    raw = ch.path.read_bytes()
    os.chmod(ch.path, 0o644)
    ch.path.write_bytes(raw[:-1])                                        # 最后一行完整，只少换行符
    clk[0] += timedelta(seconds=1)
    with pytest.raises(chain_mod.TailError):
        ch.append(_drift("c"))
    assert ch.path.read_bytes() == raw[:-1]                              # 没有接在后面
    ch.path.write_bytes(raw + b"   ")                                    # 尾部是几个空格：同样不接
    with pytest.raises(chain_mod.TailError):
        ch.append(_drift("c"))
    assert chain_mod.tail_problem(ch.path) and chain_mod.tail_problem(tmp_path / "none.jsonl") is None


@pytest.mark.parametrize("cmd", [["freeze", "--auto"], ["score"], ["act", "--item", PO[0], "--did", "照做"]])
@pytest.mark.parametrize("damage", ["half", "no_newline"])
def test_c3_writers_stop_with_rc5_on_a_broken_main_tail_and_change_nothing(cli_env, capsys, cmd, damage):
    led = cli_env
    p = led.main.path
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    p.write_bytes(raw + b'{"kind": "freeze", "se' if damage == "half" else raw[:-1])
    before = {x.name: x.read_bytes() for x in led.root.iterdir() if x.is_file()}
    assert cli(cmd) == 5
    assert "事后改动 19" in capsys.readouterr().err
    assert {x.name: x.read_bytes() for x in led.root.iterdir() if x.is_file()} == before          # 什么都没写，status.json 也没动
    assert not us.main_torn_dir(led.root).exists()                                               # 不自动修


def test_c3_main_repair_needs_confirm_then_isolates_two_phase(cli_env, capsys):
    led = cli_env
    p = led.main.path
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    half = b'{"kind": "freeze", "section": "brain", "items": [{"item_id": "x'
    p.write_bytes(raw + half)
    assert cli(["repair-tail", "--main"]) == 5 and p.read_bytes() == raw + half                  # 不带 --confirm：只打印
    assert not us.main_torn_dir(led.root).exists()
    assert cli(["repair-tail", "--main", "--confirm"]) == 0
    td = us.main_torn_dir(led.root)
    assert p.read_bytes() == raw and oct(p.stat().st_mode & 0o777) == "0o444"
    bins = [x for x in td.iterdir() if x.suffix == ".bin"]
    assert len(bins) == 1 and bins[0].read_bytes() == half and oct(bins[0].stat().st_mode & 0o777) == "0o444"
    assert [x["phase"] for x in us.read_torn_log(td)] == ["intent", "done"]
    capsys.readouterr()
    assert cli(["verify"]) == 0
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["tail_repairs"] == {"done": 1, "unfinished": 0}
    assert cli(["act", "--item", PO[0], "--did", "照做"]) == 0                                    # 修好之后照常写
    assert cli(["repair-tail", "--main", "--confirm"]) == 2                                       # 没有要修的


def test_c3_main_repair_only_adds_the_newline_for_a_complete_canonical_line(cli_env):
    led = cli_env
    p = led.main.path
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    p.write_bytes(raw[:-1])
    assert cli(["repair-tail", "--main", "--confirm"]) == 0 and p.read_bytes() == raw
    assert [x.name for x in us.main_torn_dir(led.root).iterdir()] == ["log.jsonl"]


def test_c3_verify_output_unchanged_without_main_repairs(cli_env, capsys):
    assert cli(["verify"]) == 0
    assert "tail_repairs" not in json.loads(capsys.readouterr().out.splitlines()[-1])


@pytest.mark.parametrize("point", ["after_intent", "after_bin", "after_chain"])
def test_c3_main_repair_is_idempotent_after_a_power_cut(cli_env, monkeypatch, point):
    led = cli_env
    p = led.main.path
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    p.write_bytes(raw + b'{"kind": "dri')
    _cut_at(monkeypatch, point)
    with pytest.raises(_PowerCut):
        us.repair_main_tail(led.root, clock=lambda: led.now[0])
    monkeypatch.setattr(us, "_crash", lambda p: None)
    e = us.repair_main_tail(led.root, clock=lambda: led.now[0])
    td = us.main_torn_dir(led.root)
    assert e["phase"] == "done" and p.read_bytes() == raw and [x["phase"] for x in us.read_torn_log(td)] == ["intent", "done"]
    assert sorted(x.name for x in td.iterdir()) == [e["file"], "log.jsonl"]


def test_c2_judge_scenario_cut_after_the_chain_is_truncated_before_the_log_is_written(led, monkeypatch):
    """Judge B4 的 E3b：登记写不进去时断电。两阶段之后，“链已截、登记未写”只可能是“intent 在、done 不在”，重跑补上 done。"""
    _idem, keep, tail = torn_tail(led)
    real_open = os.open
    n_log = []

    def op(path, flags, *a):
        if str(path).endswith("log.jsonl"):
            n_log.append(1)
            if len(n_log) == 2:                                              # 第一次是 intent；第二次（done）时断电
                raise _PowerCut("power loss before the done line")
        return real_open(path, flags, *a)
    monkeypatch.setattr(us.os, "open", op)
    with pytest.raises(_PowerCut):
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    monkeypatch.setattr(us.os, "open", real_open)
    assert led.chain().path.read_bytes() == keep                            # 链已截
    assert [x["phase"] for x in us.torn_log(led.root, "u01")] == ["intent"]
    v = led.verify()
    assert (v["n_tail_repairs"], v["n_tail_repairs_unfinished"]) == (0, 1)  # 没做完的那一次看得见
    e = us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert e["phase"] == "done" and led.chain().path.read_bytes() == keep
    v = led.verify()
    assert (v["n_tail_repairs"], v["n_tail_repairs_unfinished"]) == (1, 0)
    assert [x.read_bytes() for x in us.torn_dir(led.root, "u01").glob("*.bin")] == [tail]


def test_c2_torn_dir_is_synced_after_the_intent_and_after_the_bin_before_the_cut(led, monkeypatch):
    _idem, keep, tail = torn_tail(led)
    events = []
    real_fsync, real_trunc = os.fsync, os.ftruncate

    def fsync(fd):
        events.append(("fsync", _fd_path(fd)))
        return real_fsync(fd)

    def ftruncate(fd, n):
        events.append(("truncate", _fd_path(fd)))
        return real_trunc(fd, n)
    monkeypatch.setattr(us.os, "fsync", fsync)
    monkeypatch.setattr(chain_mod.os, "fsync", fsync)
    monkeypatch.setattr(us.os, "ftruncate", ftruncate)
    us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    td = str(us.torn_dir(led.root, "u01"))
    cut = events.index(("truncate", str(led.chain().path)))
    assert [e for e in events[:cut] if e == ("fsync", td)].__len__() >= 2   # intent 之后一次、.bin 之后一次


def test_j10_isolated_bytes_are_read_back_before_the_chain_is_cut(led, monkeypatch):
    """Judge B4 的 J10：搬出去的文件读回对不上就不截链。注入：写临时文件时只落一半，却报告写全了。"""
    _idem, keep, tail = torn_tail(led)
    real_write = os.write

    def lying_write(fd, b):
        if _fd_path(fd).endswith(".tmp") and len(b) > 4:
            real_write(fd, b[: len(b) // 2])
            return len(b)
        return real_write(fd, b)
    monkeypatch.setattr(us.os, "write", lying_write)
    with pytest.raises(us.RefusedError) as ex:
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert ex.value.code == "chain" and "读回" in str(ex.value)
    assert led.chain().path.read_bytes() == keep + tail                     # 链没有截


def test_j10_a_short_write_is_refused(led, monkeypatch):
    _idem, keep, tail = torn_tail(led)
    real_write = os.write

    def short(fd, b):
        if _fd_path(fd).endswith(".tmp") and len(b) > 4:
            return real_write(fd, b[:3])
        return real_write(fd, b)
    monkeypatch.setattr(us.os, "write", short)
    with pytest.raises(us.RefusedError) as ex:
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert "没有写全" in str(ex.value)                                      # 先由返回的字节数拦下，不等读回
    assert led.chain().path.read_bytes() == keep + tail


def test_j11_the_isolated_file_is_never_overwritten(led, monkeypatch):
    """Judge B4 的 J11：同名文件在检查之后、改名之前出现（并发或同一秒重跑），也不覆盖它。"""
    _idem, keep, tail = torn_tail(led)
    real_link = os.link

    def racing_link(src, dst):
        Path(dst).write_bytes(b"someone else's bytes")                      # 抢先出现的同名文件
        return real_link(src, dst)
    monkeypatch.setattr(us.os, "link", racing_link)
    with pytest.raises(FileExistsError):
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    td = us.torn_dir(led.root, "u01")
    assert [x.read_bytes() for x in td.glob("*.bin")] == [b"someone else's bytes"]
    assert led.chain().path.read_bytes() == keep + tail


def test_b6_a_short_append_write_does_not_move_the_head_and_the_chain_goes_back_to_read_only(tmp_path, monkeypatch):
    """Judge B4 3.2 的两处小事：短写之后不再写键文件、index.json、head.json；写失败之后链文件也回到 444。"""
    clk = [datetime(2026, 11, 6, 12, 0, tzinfo=UTC)]
    ch = Chain(tmp_path / "led", clock=lambda: clk[0])
    ch.append(_drift("a"))
    head, meta = ch.head_path.read_bytes(), ch.index_meta.read_bytes()
    real_write = os.write

    def short(fd, b):
        if _fd_path(fd).endswith("chain.jsonl"):
            return real_write(fd, b[:10])
        return real_write(fd, b)
    monkeypatch.setattr(chain_mod.os, "write", short)
    clk[0] += timedelta(seconds=1)
    with pytest.raises(ChainError, match="只写进了"):
        ch.append(_drift("b"))
    assert ch.head_path.read_bytes() == head and ch.index_meta.read_bytes() == meta and not ch._key_path("b").exists()
    assert oct(ch.path.stat().st_mode & 0o777) == "0o444"
    monkeypatch.setattr(chain_mod.os, "write", real_write)
    with pytest.raises(json.JSONDecodeError):
        ch.append(_drift("c"))                                           # 链尾是半行：停下（事后改动 19）

    def enospc(fd, b):
        raise OSError(28, "No space left on device")
    ch2 = Chain(tmp_path / "led2", clock=lambda: clk[0])
    ch2.append(_drift("a"))
    monkeypatch.setattr(chain_mod.os, "write", enospc)
    clk[0] += timedelta(seconds=1)
    with pytest.raises(OSError):
        ch2.append(_drift("b"))
    assert oct(ch2.path.stat().st_mode & 0o777) == "0o444"


def test_b6_a_leftover_old_index_from_a_killed_rebuild_does_not_block_the_next_one(tmp_path):
    """Judge B4 3.3：重建在“搬走旧索引”和“删掉它”之间被杀，留下非空的 index.old.<pid>；同一个 pid 的下一次重建不能因此失败。"""
    clk = [datetime(2026, 11, 6, 12, 0, tzinfo=UTC)]
    ch = Chain(tmp_path / "led", clock=lambda: clk[0])
    ch.append(_drift("a"))
    left = ch.root / f"index.old.{os.getpid()}"
    (left / "zz").mkdir(parents=True)
    (left / "zz" / "f").write_text("1 0")
    ch._write_meta(0, None, 0)                                           # 下一次追加必然重建
    clk[0] += timedelta(seconds=1)
    ch.append(_drift("b"))
    assert (left / "zz" / "f").read_text() == "1 0"                     # 留下的东西不动
    with pytest.raises(DuplicateKeyError):
        ch.append(_drift("a"))
    assert ch.verify()["ok"]


# ============================================================================ APP-B7：Judge B6 的 C1、C2、J28
SHIM = '''import json, os, runpy, sys
from quantmind.v2.decision_ledger.timing import Calendar
DAYS = json.loads(os.environ["SHIM_DAYS"])
Calendar.load = classmethod(lambda c, lake=None: Calendar(DAYS))          # 测试用：交易日历不读生产的数据湖
args = [a for a in sys.argv[1:] if a != "-u"]
assert args[0] == "-m"
sys.argv = [args[1], *args[2:]]
runpy.run_module(args[1], run_name="__main__", alter_sys=True)
'''


def _break_tail(p: Path, kind: str) -> bytes:
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    p.write_bytes(raw + b'{"seq": 99, "kind": "freeze", "se' if kind == "half" else raw[:-1])
    os.chmod(p, 0o444)
    return p.read_bytes()


@pytest.mark.parametrize("kind", ["half", "no_newline"])
def test_c1_b7_the_nightly_script_ends_with_rc5_and_status_json_says_the_tail_is_broken(led, tmp_path, kind):
    """Judge B6 的 C1（变异 J16）：拿真的坏尾巴把 decision_ledger_daily.sh 整个跑一遍。冻结、打分返回 5、什么都不写；
    verify 不崩，status.json 如实写成尾部损坏；脚本最后的退出码是 5，不是 4。"""
    _w = lambda p, t: (p.write_text(t), p.chmod(0o755))  # noqa: E731
    shim = tmp_path / "shim.py"
    shim.write_text(SHIM)
    py = tmp_path / "py.sh"
    _w(py, f'#!/bin/bash\nexec {sys.executable} {shim} "$@"\n')
    ru = tmp_path / "run_unit.sh"
    _w(ru, '#!/bin/bash\nCWD=$PWD\nwhile [ $# -gt 0 ] && [ "$1" != "--" ]; do case "$1" in --cwd) CWD=$2; shift 2;; *) shift;; esac; done\nshift\n'
           'echo "UNIT $*" >> "$UNIT_LOG"\ncd "$CWD" && "$@"\n')
    old_status = {"run_at": "2026-11-07T01:00:00+08:00", "decision_date": D, "chain": {"n": 4, "verify_ok": True}, "all_ok": True}
    (led.root / "status.json").write_text(json.dumps(old_status))
    broken = _break_tail(led.main.path, kind)
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "QM_PY": str(py), "QM_RUN_UNIT": str(ru), "QM_LOCK_DIR": str(tmp_path / "locks"),
           "QM_DECISION_LEDGER_DIR": str(led.root), "SHIM_DAYS": json.dumps(DAYS), "UNIT_LOG": str(tmp_path / "units.log")}
    r = subprocess.run(["bash", str(REPO / "scripts/v2/decision_ledger_daily.sh")], capture_output=True, text=True, env=env, check=False, timeout=300)
    assert r.returncode == 5, (r.stdout[-1500:], r.stderr[-1500:])
    assert "freeze rc=5" in r.stdout and "verify rc=5" in r.stdout and "finished rc=5" in r.stdout and "finished rc=4" not in r.stdout
    assert "Traceback" not in r.stderr + r.stdout
    assert [x.split()[1] for x in (tmp_path / "units.log").read_text().splitlines()].count("env") >= 2     # 冻结、校验真的起了
    st = json.loads((led.root / "status.json").read_text())
    assert st["chain"]["verify_ok"] is False and st["chain"]["tail_ok"] is False and "换行符" in st["chain"]["tail"]
    assert st["chain"]["n"] == len(led.main.read_complete()) == (3 if kind == "half" else 2) and st["decision_date"] == D                                       # 只数完整的行
    assert led.main.path.read_bytes() == broken and not us.main_torn_dir(led.root).exists()           # 不自动修


def test_c1_b7_verify_on_a_good_tail_writes_exactly_the_same_status_as_before(cli_env, capsys):
    """尾巴是好的时候，status.json 的字段与以前完全相同（不多 tail_ok 之类的键）。"""
    led = cli_env
    (led.root / "status.json").write_text(json.dumps({"decision_date": D}))
    assert cli(["verify"]) == 0
    st = json.loads((led.root / "status.json").read_text())
    assert set(st["chain"]) == {"n", "head", "verify_ok"} and st["chain"]["verify_ok"] is True
    assert "tail_ok" not in json.loads(capsys.readouterr().out.splitlines()[-1])


def _cut_then_append(led, monkeypatch, kind: str, user: bool):
    """事后改动 20.2 的场景：截链（或补换行符）之后、写 done 之前断电，然后链上又追加了一条。返回 (链, torn 目录, 修一次的函数)。"""
    if user:
        _idem, keep, tail = torn_tail(led) if kind == "half" else (None, None, None)
        ch, td = led.chain(), us.torn_dir(led.root, "u01")
        fix = lambda: us.repair_tail(led.root, "u01", clock=lambda: led.now[0])  # noqa: E731
        if kind != "half":
            led.seen(CARD)
            led.act(CARD)
            _break_tail(ch.path, "no_newline")
    else:
        ch, td = led.main, us.main_torn_dir(led.root)
        _break_tail(ch.path, kind)
        fix = lambda: us.repair_main_tail(led.root, clock=lambda: led.now[0])  # noqa: E731
    _cut_at(monkeypatch, "after_chain")
    with pytest.raises(_PowerCut):
        fix()
    monkeypatch.setattr(us, "_crash", lambda p: None)
    assert [x["phase"] for x in us.read_torn_log(td)] == ["intent"]
    led.now[0] += timedelta(minutes=3)
    if user:
        led.seen(PO[0], ref=led.ref())                                                     # 之后用户链又写了一条（回执）
    else:
        Chain(led.root, clock=lambda: led.now[0]).append(_drift("later"))                  # 之后冻结之类又往主链写了一条
    return ch, td, fix


@pytest.mark.parametrize("user", [False, True])
@pytest.mark.parametrize("kind", ["half", "no_newline"])
def test_c2_b7_a_finished_but_unlogged_repair_is_logged_even_after_later_appends(led, monkeypatch, user, kind):
    """Judge B6 的 C2（t3.py 的 D 段）：重跑能认出“上一次已经截好但没登记”，补写 done；链和后来追加的内容一个字节都不动。"""
    ch, td, fix = _cut_then_append(led, monkeypatch, kind, user)
    before, files = ch.path.read_bytes(), sorted(x.name for x in td.iterdir())
    led.now[0] += timedelta(minutes=1)
    e = fix()
    assert e["phase"] == "done" and ch.path.read_bytes() == before
    log = us.read_torn_log(td)
    assert [x["phase"] for x in log] == ["intent", "done"] and log[1]["intent_at"] == log[0]["at"] and us.open_repairs(log) == []
    assert sorted(x.name for x in td.iterdir()) == files                                     # torn/ 里只多了登记里的一行
    with pytest.raises(us.RefusedError) as ex:
        fix()                                                                               # 第三次：没有要修的
    assert ex.value.code == "tail"


@pytest.mark.parametrize("user", [False, True])
def test_c2_b7_then_a_new_torn_tail_is_repaired_in_the_same_run(led, monkeypatch, user):
    """Judge B6 的 t3b.py：卡住的那一次之后又来一次真正的半行。一次重跑先补登记旧的，再按新的一次处理现在的半行。"""
    ch, td, fix = _cut_then_append(led, monkeypatch, "half", user)
    good = ch.path.read_bytes()
    _break_tail(ch.path, "half")
    half = ch.path.read_bytes()[len(good):]
    if not user:
        assert cli_rc(led, ["freeze", "--auto"]) == 5                                     # 冻结仍是 5，但现在不再卡死
    led.now[0] += timedelta(minutes=1)
    e = fix()
    assert e["phase"] == "done" and ch.path.read_bytes() == good
    log = us.read_torn_log(td)
    assert [x["phase"] for x in log] == ["intent", "done", "intent", "done"] and us.open_repairs(log) == []
    bins = sorted(x for x in td.iterdir() if x.suffix == ".bin")
    assert len(bins) == 2 and half in [b.read_bytes() for b in bins]


def cli_rc(led, args):
    old = os.environ.get("QM_DECISION_LEDGER_DIR")
    os.environ["QM_DECISION_LEDGER_DIR"] = str(led.root)
    try:
        return cli(args)
    finally:
        if old is None:
            del os.environ["QM_DECISION_LEDGER_DIR"]
        else:
            os.environ["QM_DECISION_LEDGER_DIR"] = old


@pytest.mark.parametrize("damage", ["no_bin", "bad_line", "broken_hash"])
def test_c2_b7_one_condition_off_means_refused_and_nothing_moves(led, monkeypatch, damage):
    ch, td, fix = _cut_then_append(led, monkeypatch, "half", False)
    it = us.read_torn_log(td)[0]
    if damage == "no_bin":
        (td / it["file"]).chmod(0o644)
        (td / it["file"]).rename(td / "elsewhere.bin")
    else:
        raw = ch.path.read_bytes()
        os.chmod(ch.path, 0o644)
        off = it["offset"]
        line = raw[off:].split(b"\n", 1)[0]
        new = line.replace(b'"seq":', b'"seq" :') if damage == "bad_line" else line.replace(b'"later"', b'"LATER"')
        ch.path.write_bytes(raw[:off] + new + raw[off + len(line):])
        os.chmod(ch.path, 0o444)
    before = (ch.path.read_bytes(), sorted(x.name for x in td.iterdir()), (td / "log.jsonl").read_bytes())
    with pytest.raises(us.RefusedError) as ex:
        fix()
    assert ex.value.code == "chain"
    assert (ch.path.read_bytes(), sorted(x.name for x in td.iterdir()), (td / "log.jsonl").read_bytes()) == before


@pytest.mark.parametrize("what", ["file", "symlink_to_dir", "dangling_symlink"])
def test_j28_torn_that_is_not_a_plain_directory_is_refused(led, tmp_path, what):
    """Judge B6 的 J28：torn 是普通文件、指向别处的符号链接、悬空的符号链接，一律拒绝，链和别处都不动。"""
    _idem, keep, tail = torn_tail(led)
    td = us.torn_dir(led.root, "u01")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if what == "file":
        td.write_text("i am a file")
    elif what == "symlink_to_dir":
        td.symlink_to(elsewhere)
    else:
        td.symlink_to(tmp_path / "nowhere")
    with pytest.raises(us.RefusedError) as ex:
        us.repair_tail(led.root, "u01", clock=lambda: led.now[0])
    assert ex.value.code == "chain" and led.chain().path.read_bytes() == keep + tail
    assert list(elsewhere.iterdir()) == [] and not (tmp_path / "nowhere").exists()



@pytest.mark.parametrize("cmd", [["freeze", "--auto"], ["score"], ["act", "--item", PO[0], "--did", "照做"]])
def test_b8_k06_a_broken_tail_stops_before_the_calendar_is_read(cli_env, monkeypatch, capsys, cmd):
    """Judge B7 的 K06：尾巴坏了时，冻结、打分、动作连交易日历都不读（事后改动 20.1 第 4 条）。"""
    led = cli_env
    _break_tail(led.main.path, "half")

    def boom(c, lake=None):
        raise AssertionError("尾巴坏了还去读交易日历")
    monkeypatch.setattr(Calendar, "load", classmethod(boom))
    assert cli(cmd) == 5


# ============================================================================ APP-B9：H1，冻结哈希前 16 位全是数字时用户链照样能写（D1 事后改动 23.1）
def test_b9_all_digit_ref_can_be_written_to_the_user_chain_and_verified(tmp_path):
    ref = "1234567890123456"
    ch = us.user_chain(tmp_path, "u01")
    seen = ch.append({"kind": "seen", "key": f"seen:freeze:{ref}:{D}:paper_orders:600000.SH:buy", "ref_kind": "freeze", "ref": ref,
                      "item_id": f"{D}:paper_orders:600000.SH:buy", "decision_date": D, "client": "a1.0.0"})
    act = ch.append({"kind": "user_action", "key": "act:1", "item_id": f"{D}:paper_orders:600000.SH:buy", "view_ref": {"ref_kind": "freeze", "ref": ref},
                     "batch": {"id": "9" * 32, "n": 1, "i": 0}, "did": "照做",
                     "act_deadline": iso(datetime(2030, 1, 1, tzinfo=UTC))})
    assert seen["ref"] == ref and act["view_ref"]["ref"] == ref
    assert not [e for e in ch.verify().get("errors", []) if "金额" in e]
    with pytest.raises(PrivacyError):                                                     # 同样的值放在别的键下照常拦
        ch.append({"kind": "user_action", "key": "act:2", "note": ref})

