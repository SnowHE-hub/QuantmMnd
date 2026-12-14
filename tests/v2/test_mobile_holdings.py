"""站长持仓的比例版（APP-B5；预登记 W13.1、W14.1、W14.2、W19.2）.

持仓库是夹具里现造的假库（临时目录），里面的股数、成本、市值、本金、账户名都是认得出的金丝雀。
产物写在 /dev/shm 下的临时目录（内存文件系统），用完就清。沿用导出测试的文件审计钩子：
每个测试结束都确认没有打开、列出或创建过真实的个人目录。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

import pytest
import shm_guard
from test_mobile_export import _touched

from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.timing import Calendar, iso
from quantmind.v2.holdings.store import HoldingsStore
from quantmind.v2.memfs import fs_type, on_memory_fs, under_personal
from quantmind.v2.mobile_holdings import amounts, ratio, task
from quantmind.v2.mobile_holdings.store_ro import ReadOnlyError, ReadOnlyStore

REPO = Path(__file__).resolve().parents[2]
AS_OF = "2026-10-23"
NOW = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)               # 任务的运行时刻：故意离 as_of 很远
ACCOUNT = "金丝雀账户甲"
# 这些值只在假持仓库和假诊断结果里出现；产物、事件、日志里一个都不许有
CANARY = ["31400", "27.1828", "853492", "284497", "987654", "16180", "777777", "25.55", "27.17", "0.0189", ACCOUNT, "金丝雀", "买入逻辑原文", "9300"]
ACTS = ["止损卖出", "坚定持有", "分批止盈"]
MV = {"600000.SH": 853492.57, "300750.SZ": 284497.52, "688981.SH": None}


@pytest.fixture(autouse=True)
def no_personal_dir(monkeypatch):
    for k in ("QM_MOBILE_HOLDINGS", "QM_MOBILE_HOLDINGS_DIR", "QM_MOBILE_HOLDINGS_ACCOUNT", "QM_DECISION_VIEW_LOG", "QM_V2_HOLDINGS_DB"):
        monkeypatch.delenv(k, raising=False)
    _touched.clear()
    yield
    assert _touched == []


@pytest.fixture
def shm():
    assert fs_type(Path("/dev/shm")) == "tmpfs"
    d = shm_guard.mkdtemp("qm-b5-test-")                                # 测试进程被强杀也会删掉（S2-6）
    yield d
    shm_guard.release(d)


@pytest.fixture
def db(tmp_path, make_ref):
    """假持仓库：一个账户、三只票。用普通的 HoldingsStore 建（这是夹具，不是被测代码）。"""
    p = tmp_path / "fake_store/holdings.sqlite"
    st = HoldingsStore(p, refdata=make_ref())
    st.create_account(ACCOUNT, "均衡", capital=987654.32)
    for t, n in (("600000.SH", 31400), ("300750.SZ", 9300), ("688981.SH", 200)):
        st.add_lot(ACCOUNT, ticker=t, buy_date="2026-10-12", shares=n, price=27.1828, fees=5.0, rationale="买入逻辑原文", note="金丝雀备注")
    return p


@pytest.fixture
def world(tmp_path, shm, db, monkeypatch):
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(db))
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm / "out"))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    monkeypatch.setenv("QM_MOBILE_HOLDINGS", "1")
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    return {"out": shm / "out", "led": tmp_path / "led", "db": db, "file": shm / "out/users/u01/holdings_ratio.json"}


def fake_diagnose(store, account, acts=ACTS):
    """假的诊断：确实从（只读的）持仓库里读了批次，结果里带着全部不该出去的字段。"""
    rows = []
    for i, lot in enumerate(sorted(store.list_lots(account), key=lambda x: x["id"])):
        t = lot["ticker"]
        rows.append({"ticker": t, "name": {"600000.SH": "浦发银行", "300750.SZ": "宁德时代", "688981.SH": "中芯国际"}[t], "board": "MAIN", "action": acts[i],
                     "triggered_rules": [["R1_atr_stop", "R2_ma_break"], [], ["R3b_tp_ladder"]][i],
                     "reason": "[R1] 跌破摊薄成本 27.1828", "suggested_shares": 31400, "estimated_sell": {"net_cash": 777777.77},
                     "price_levels": {"stop": 25.55}, "evidence_ids": [f"holding:{t}:{AS_OF}"],
                     "position": {"shares": lot["shares"], "sellable_today": lot["shares"], "avg_cost": 27.1828, "diluted_cost": 27.1828, "close": 27.17,
                                  "market_value": MV[t], "unrealized_pnl": -16180.33, "unrealized_pct": -0.0189, "open_date": "2026-10-12",
                                  "holding_days": 11 + i, "weight": 0.5},
                     "rules": [{"rule_id": "R1", "numbers": {"cost": 27.1828}}], "rationales": [{"rationale": lot["rationale"]}]})
    return {"as_of": AS_OF, "account": {"id": 1, "name": account, "capital": 987654.32}, "holdings": rows, "meta": {"total_mv": 1137990.09},
            "summary": {"止损卖出": 1}}


def go(**kw):
    return task.run(clock=lambda: NOW, diagnose=kw.pop("diagnose", fake_diagnose), **kw)


def all_output(w) -> bytes:
    """产物目录和账本目录里的全部字节（盐是随机字节，不算）。"""
    out = b""
    for root in (w["out"], w["led"]):
        for p in sorted(root.rglob("*")) if root.exists() else []:
            if p.is_file() and p.name != ".salt":
                out += p.read_bytes()
    return out


# W23.7：已知的随机字段，只按字段名加整值形状删（整段换成 #）。值多一个、少一个字符，有大写或非十六进制字符，或者字段名不在表里，都不删
_RANDOM_FIELDS = re.compile(r'"(?:digest|hash|prev_hash|sha256)": ?"[0-9a-f]{64}"'
                            r'|"key": ?"view:[a-z_]+:[0-9]{4}-[0-9]{2}-[0-9]{2}:[0-9a-f]{64}"'
                            r'|"decision_item_id": ?"pv:[0-9a-f]{16}:[0-9a-f]{16}"'
                            r'|"recorded_at": ?"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})?"')
# 数字之间的千分位：和 amounts._SEP 同一组。那一组里的 U+00A0、U+2009、U+202F 经 NFKC 都变成空格，所以 NFKC 之后只剩这四个
_SEP = re.compile(r"(?<=\d)[,_' ](?=\d{3}(?!\d))")


def _scrub(text: str) -> str:
    return _RANDOM_FIELDS.sub("#", text)


def leaked(canary: str, blob: bytes) -> bool:
    """金丝雀在 blob 里出现没有（W23.7，替换 W23.6 的前后边界判断）。

    1. 先删已知的随机字段：随机盐算的摘要和 `key`、`pv:` 编号、sha256、账本行的哈希、真实时钟的 `recorded_at`。
       这些值每次都不同，纯数字的金丝雀会偶然出现在里面；删完之后剩下的内容每次都一样。
    2. 再做 NFKC（全角转半角），去掉数字之间的千分位分隔（和产品的边界断言同一组）。
    3. 最后严格按子串比，所有金丝雀都一样：`v9300`、`600000.SH9300`、`9,300`、`９３００` 都算出现。"""
    text = _SEP.sub("", unicodedata.normalize("NFKC", _scrub(blob.decode("utf-8", "replace"))))
    return unicodedata.normalize("NFKC", canary) in text


def test_leaked_is_a_strict_substring_after_scrubbing_known_random_fields():
    """W23.7：已知随机字段里的片段不算；其余一律按子串比，比之前先 NFKC、去千分位。"""
    h64 = "3cce12e0d8ed6fc41ccd7b60ab350b7fcc3b0c0546120239885a52ca8afdafc9"
    hexes = [h64[:30] + "9300" + h64[34:], "9300" + h64[4:], h64[:60] + "9300"]
    assert all(len(h) == 64 and "9300" in h for h in hexes) and "9300" not in h64
    for h in hexes:                                                     # 已知字段：不算
        for blob in (f'{{"digest":"{h}"}}', f'"hash":"{h}",', f'"prev_hash":"{h}"', f'{{"sha256": "{h}"}}', f'{{"seq": 1, "hash": "{h}", "n_keys": 1}}',
                     f'"key":"view:diagnosis_ratio:2026-10-23:{h}"'):
            assert "9300" in blob and not leaked("9300", blob.encode()), blob
    for blob in ('{"decision_item_id":"pv:d437930005550324:0123456789abcdef","ticker":"600000.SH"}', '"decision_item_id": "pv:0123456789abcdef:a75adf88b3989300"',
                 '"recorded_at":"2026-11-20T09:14:05.093001+08:00"', '{"seq": 1, "recorded_at": "2026-11-20T09:14:05.129300+08:00"}',
                 '"recorded_at":"2026-11-20T09:14:05.129300Z"'):
        assert "9300" in blob and not leaked("9300", blob.encode()), blob
    for blob in (f'"digest":"{h64[:59]}9300"', f'"digest":"{h64[:61]}9300"', f'"hash":"{hexes[0].upper()}"', f'"hash":"{hexes[0][:63]}g"',   # 形状不对：不删，算
                 f'"source":"{hexes[0]}"', f'"sha":"{hexes[1]}"', f'"key":"view:diagnosis_ratio:{hexes[2]}"', '"decision_item_id":"pv:0123456789abcdef:a75adf88b39893000"',
                 '"recorded_at":"x9300"', '"generated_at":"2026-11-20T09:14:05.093001+08:00"', f'{{"digest":"{h64}","n":9300}}'):
        assert leaked("9300", blob.encode()), blob
    for blob in ("x9300", "v9300", " v9300", "shares9300", "600000.SH9300", "S9300.SZ", "9300ab", "0x9300", "9300e2", "a=9300b",   # K1 这一类：紧挨字母也算
                 '"source":"站长持仓 v9300"', '{"shares": 9300}', '{"shares":9300,', '"9300"', "[9300]", "9300", "9300.0", "持有 9300 股", "9300股", "共9300",
                 "x=9300;", "-9300", "q 9300\n"):
        assert leaked("9300", blob.encode("utf-8")), blob
    fw = "".join(chr(0xFF10 + int(d)) for d in "9300")                 # 全角数字
    for blob in ("9,300", "9 300", fw, "9" + chr(0xFF0C) + "300", "9" + chr(0x3000) + "300", "9_300", "9'300", "持有 9,300 股", '{"s":"9 300"}', f'"s":"{fw}股"'):
        assert leaked("9300", blob.encode("utf-8")), ascii(blob)
    seps = re.search(r"\[(.*?)\]", amounts._SEP.pattern).group(1)     # 产品边界断言认的每一个千分位分隔符，这里都认
    assert len(seps) == 7
    for ch in seps:
        assert leaked("9300", f"9{ch}300".encode()) and leaked("987654", f"987{ch}654.32".encode()), hex(ord(ch))
    assert leaked("987654", b"987,654.32") and leaked("16180", b'{"pnl": -16,180.33}') and leaked("27.17", "２７．１７".encode())
    assert leaked("16180", b"161800") and leaked("31400", b"231400") and leaked("9300", b"93000")   # 严格子串：别的数里含着金丝雀也算（W23.7 的代价）
    assert not leaked("9300", b"93,00") and not leaked("9300", b"9,3000") and not leaked("9300", b'{"shares": 9301}') and not leaked("9300", b"930 0")
    assert leaked("27.17", b"x27.17y") and leaked("0.0189", b"-0.01890") and leaked("金丝雀", "a金丝雀b".encode())
    assert not leaked("27.17", h64.encode()) and not leaked("金丝雀", h64.encode())


# ---------------------------------------------------------------------------- 开关和目标目录
def test_disabled_by_default_opens_nothing(world, monkeypatch):
    monkeypatch.delenv("QM_MOBILE_HOLDINGS")

    def boom():
        raise AssertionError("开关没开就不该打开持仓库")
    assert task.run(open_store=boom, diagnose=fake_diagnose) == (0, {"status": "disabled", "published": False})
    assert not world["out"].exists() and not world["led"].exists()
    for v in ("0", "true", "yes", ""):
        monkeypatch.setenv("QM_MOBILE_HOLDINGS", v)
        assert task.run(open_store=boom)[1]["status"] == "disabled"


def test_cli_prints_disabled_and_exits_zero(tmp_path):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1"}
    (tmp_path / "home").mkdir()
    r = subprocess.run([sys.executable, "-m", "quantmind.v2.mobile_holdings", "run"], env=env, capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 0 and json.loads(r.stdout) == {"published": False, "status": "disabled"}
    assert list((tmp_path / "home").iterdir()) == []


def test_target_must_be_a_memory_filesystem(world, tmp_path, monkeypatch):
    def boom():
        raise AssertionError("目标不对就不该打开持仓库")
    disk = tmp_path / "on_disk"
    assert fs_type(tmp_path) not in ("tmpfs", "ramfs") and not on_memory_fs(disk)
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(disk))
    rc, st = task.run(open_store=boom)
    assert rc == 2 and st["status"] == "refused" and "内存文件系统" in st["reason"] and not disk.exists()
    link = world["out"].parent / "link"
    link.symlink_to(disk)                                                # 内存文件系统上的符号链接，指向磁盘
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(link / "out"))
    assert task.run(open_store=boom)[0] == 2 and not disk.exists()
    world["out"].mkdir()
    (world["out"] / "users").symlink_to(world["out"].parent)             # 目标里面有符号链接
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(world["out"]))
    rc, st = task.run(open_store=boom)
    assert rc == 2 and "符号链接" in st["reason"]
    personal = Path.home() / ".local/share/quantmind/personal/out"
    assert under_personal(personal) and under_personal(personal.parent.parent) and not under_personal(Path.home() / ".local/share/quantmindx")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(personal))          # 只比写法，不碰那个目录（审计钩子守着）
    rc, st = task.run(open_store=boom)
    assert rc == 2 and "个人目录" in st["reason"]
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_DIR")
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert task.run(open_store=boom)[0] == 2


# ---------------------------------------------------------------------------- 比例版、白名单、金丝雀
def test_ratio_file_has_only_whitelisted_fields_and_no_canary(world, capsys):
    before = (world["db"].read_bytes(), world["db"].stat().st_mtime_ns)
    rc, st = go()
    assert rc == 0 and st["status"] == "ok" and st["published"] and st["as_of"] == AS_OF and set(st) == {"status", "published", "as_of", "sha256"}
    raw = world["file"].read_bytes()
    assert hashlib.sha256(raw).hexdigest() == st["sha256"]
    doc = json.loads(raw)
    assert set(doc) == {"schema_version", "status", "reason", "as_of", "generated_at", "source", "data"}
    assert (doc["status"], doc["reason"], doc["as_of"], doc["generated_at"]) == ("ok", None, AS_OF, iso(NOW))
    d = doc["data"]
    assert set(d) == {"page", "page_raw", "view", "items", "recordable", "notes"} and d["recordable"] is True and d["notes"] == []
    page = d["page"]
    assert set(page) == {"as_of", "whitelist", "holdings"} and page["as_of"] == AS_OF and page["whitelist"] == "hr-2"
    assert page["holdings"] == [
        {"ticker": "600000.SH", "name": "浦发银行", "weight_pct": 75.0, "holding_days": 11, "action": "止损卖出", "rules": ["R1_atr_stop", "R2_ma_break"]},
        {"ticker": "300750.SZ", "name": "宁德时代", "weight_pct": 25.0, "holding_days": 12, "action": "坚定持有", "rules": []},
        {"ticker": "688981.SH", "name": "中芯国际", "weight_pct": None, "holding_days": 13, "action": "分批止盈", "rules": ["R3b_tp_ladder"]}]     # 没有市值的行：占比为空，分母不含它
    assert json.loads(d["page_raw"]) == page and d["page_raw"].encode("utf-8") == vw.page_bytes(page)
    blob = all_output(world) + capsys.readouterr().out.encode("utf-8") + json.dumps(st, ensure_ascii=False).encode("utf-8")
    rest = _scrub(blob.decode("utf-8", "replace"))                       # W23.7：删完已知随机字段，剩下的每次都一样；产品加了新的随机字段，这里每次都红
    assert not re.search(r"[0-9A-Fa-f]{16}", rest), re.search(r"[0-9A-Fa-f]{16}", rest).group(0)
    assert set(re.findall(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+Z-]+", rest)) <= {iso(NOW)}     # 只剩测试固定的时钟
    for c in CANARY:
        assert not leaked(c, blob), c                                   # 股数、成本、市值、本金、盈亏、价位、账户名、买入逻辑：一个都没有出去
    for word in (b"shares", b"cost", b"market_value", b"capital", b"pnl", b"price", b"account", b"reason", b"rule_id", b"numbers", b"amount",
                 b"unrealized", b"levels", b"take_profit"):                   # hr-2 只有规则编号：没有规则的说明、数、价位、浮动比例（W21）
        assert word not in d["page_raw"].encode("utf-8") and (word == b"reason" or word not in raw), word
    assert (world["db"].read_bytes(), world["db"].stat().st_mtime_ns) == before             # 持仓库一个字节都没有变
    assert sorted(x.name for x in world["db"].parent.iterdir()) == ["holdings.sqlite"]       # 旁边没有多出日志文件
    u = world["file"].parent
    assert sorted(x.name for x in u.iterdir()) == ["holdings_ratio.json", "last_run.json"]
    assert all(x.stat().st_mode & 0o777 == 0o600 for x in u.iterdir())
    assert all(p.stat().st_mode & 0o777 == 0o700 for p in (world["out"], world["out"] / "users", u)) and on_memory_fs(world["file"])
    last = json.loads((u / "last_run.json").read_text())
    assert last == {"at": iso(NOW), "rc": 0, **st}


_TWICE = """
import json, sys
sys.path[:0] = [__REPO__, __TESTS__]
import test_mobile_holdings as t
from test_mobile_export import _touched
rc, st = t.go()
print("RESULT " + json.dumps({"rc": rc, "st": st, "touched": list(_touched)}, ensure_ascii=False))
"""


def test_ratio_output_is_byte_identical_across_two_processes_after_scrubbing(tmp_path, shm, db):
    """W23.8（Judge P-2）：同一流程在两个新进程里各跑一次（同一个固定时钟 NOW、同一个假库；盐照旧随机），
    产物、账本、标准输出、状态拼起来删掉已知随机字段之后必须逐字节相同。上面那条只认 16 位以上十六进制和 ISO 时间戳；
    这条认任何每次不同的东西：uuid4、epoch 浮点、耗时秒数、短十六进制、pid、端口号。
    W23.9（Judge R-1）：两个进程用不同的 PYTHONHASHSEED（1、2），集合这类按哈希排的迭代顺序写进产物也能抓到。"""
    blobs = []
    for i in (1, 2):
        w = {"out": shm / f"r{i}/out", "led": tmp_path / f"r{i}/led"}
        (tmp_path / f"r{i}/home").mkdir(parents=True)
        (shm / f"r{i}").mkdir(mode=0o700)
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / f"r{i}/home"), "PYTHONHASHSEED": str(i), "PYTHONDONTWRITEBYTECODE": "1",
               "QM_V2_HOLDINGS_DB": str(db), "QM_MOBILE_HOLDINGS_DIR": str(w["out"]), "QM_DECISION_LEDGER_DIR": str(w["led"]),
               "QM_MOBILE_HOLDINGS": "1", "QM_DECISION_VIEW_LOG": "1"}
        code = _TWICE.replace("__REPO__", repr(str(REPO))).replace("__TESTS__", repr(str(REPO / "tests/v2")))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=tmp_path, check=False, timeout=300)
        line = [x for x in r.stdout.splitlines() if x.startswith("RESULT ")]
        assert r.returncode == 0 and line, r.stderr[-800:]
        res = json.loads(line[0][7:])
        assert res["rc"] == 0 and res["st"]["published"] and res["touched"] == [], res
        printed = "".join(x + "\n" for x in r.stdout.splitlines() if not x.startswith("RESULT "))
        blobs.append(all_output(w) + printed.encode("utf-8") + json.dumps(res["st"], ensure_ascii=False).encode("utf-8"))
    a, b = (_scrub(x.decode("utf-8", "replace")) for x in blobs)
    assert blobs[0] != blobs[1] and a.count("#") >= 10                     # 盐不同，原始字节确实不同；删掉的已知字段不止一两处
    assert a == b, next((a[max(0, k - 80):k + 80], b[max(0, k - 80):k + 80]) for k in range(min(len(a), len(b)) + 1) if k == min(len(a), len(b)) or a[k] != b[k])


def test_view_event_is_on_the_ratio_page_and_can_be_rechecked(world):
    go()
    d = json.loads(world["file"].read_bytes())["data"]
    rows = vw.view_chain(world["led"]).read()
    assert len(rows) == 1
    ev = rows[0]
    assert set(ev) == {"schema", "kind", "key", "page", "decision_date", "digest", "seq", "recorded_at", "prev_hash", "hash"}      # 事件字段不变（W13.1）
    assert (ev["kind"], ev["page"], ev["decision_date"]) == ("view", "diagnosis_ratio", AS_OF)       # 决策日取页面的 as_of，不取运行时刻（W14.1）
    salt = vw.load_salt(world["led"])
    assert ev["digest"] == hmac.new(salt, d["page_raw"].encode("utf-8"), hashlib.sha256).hexdigest() == d["view"]["digest"]
    assert d["view"] == {"page": "diagnosis_ratio", "decision_date": AS_OF, "digest": ev["digest"]}
    assert [x["ticker"] for x in d["items"]] == [r["ticker"] for r in d["page"]["holdings"]]
    for it, r in zip(d["items"], d["page"]["holdings"], strict=True):
        m = vw.ITEM_RE.match(it["decision_item_id"])
        assert m and m.group(1) == ev["digest"][:16]
        assert it["decision_item_id"] == vw.row_id(salt, ev["digest"], d["page_raw"].encode("utf-8"), r["ticker"], r["action"])
    assert len({x["decision_item_id"] for x in d["items"]}) == 3 and "decision_item_id" not in d["page_raw"]
    chk = vw.check_page(rows, json.loads(d["page_raw"]))                 # view-check：用下发文件里的原文复算，能对上
    assert chk["digest"] == ev["digest"] and [m["page"] for m in chk["matches"]] == ["diagnosis_ratio"]
    assert vw.check_page(rows, d["page"] | {"whitelist": "hr-1"})["matches"] == []
    assert not Chain(world["led"]).path.exists()                         # 主链没有被碰
    assert vw.view_chain(world["led"]).verify(Calendar([AS_OF, "2026-10-26"]))["ok"]


def test_same_version_is_recorded_once_and_a_changed_version_once_more(world):
    go()
    first = world["file"].read_bytes()
    task.run(clock=lambda: datetime(2026, 11, 21, 2, 0, tzinfo=UTC), diagnose=fake_diagnose)       # 第二天再跑：内容没变
    again = json.loads(world["file"].read_bytes())
    assert again["data"] == json.loads(first)["data"] and again["generated_at"] != json.loads(first)["generated_at"]
    assert len(vw.view_chain(world["led"]).read()) == 1                  # 只记第一次
    shutil.rmtree(world["out"])                                          # 电脑重启：内存文件系统清空
    assert go()[0] == 0 and json.loads(world["file"].read_bytes())["data"] == json.loads(first)["data"]
    assert len(vw.view_chain(world["led"]).read()) == 1                  # 重新生成的是同一版，不多记
    go(diagnose=lambda s, a: fake_diagnose(s, a, ["坚定持有", "坚定持有", "分批止盈"]))             # 持仓在桌面改过后重算：内容变了
    rows = vw.view_chain(world["led"]).read()
    assert len(rows) == 2 and rows[1]["decision_date"] == AS_OF and rows[1]["digest"] != rows[0]["digest"]       # 多记一条，决策日不变（W14.1）
    assert json.loads(world["file"].read_bytes())["data"]["view"]["digest"] == rows[1]["digest"]


def test_without_the_view_switch_there_is_no_event_and_rows_are_not_recordable(world, monkeypatch):
    monkeypatch.delenv("QM_DECISION_VIEW_LOG")
    assert go()[0] == 0
    d = json.loads(world["file"].read_bytes())["data"]
    assert d["view"] is None and d["items"] == [] and d["recordable"] is False and "不能记录" in d["notes"][0] and len(d["page"]["holdings"]) == 3
    assert not world["led"].exists()                                     # 没有盐，没有链


def test_no_holdings_is_published_but_not_recorded(world):
    assert go(diagnose=lambda s, a: {"as_of": AS_OF, "holdings": []})[0] == 0
    doc = json.loads(world["file"].read_bytes())
    assert doc["status"] == "ok" and doc["data"]["page"] == {"as_of": AS_OF, "whitelist": "hr-2", "holdings": []}
    assert doc["data"]["view"] is None and doc["data"]["notes"] == ["现在没有持仓"] and not (world["led"] / "views/chain.jsonl").exists()


def test_event_failure_means_nothing_is_published(world):
    (world["led"] / "views").mkdir(parents=True)
    (world["led"] / "views/.salt").write_bytes(b"x" * 32)
    os.chmod(world["led"] / "views/.salt", 0o644)                        # 盐的权限过宽：事件写不成
    rc, st = go()
    assert rc == 3 and st == {"status": "failed", "published": False, "error": "PermissionError"}
    assert not world["file"].exists() and json.loads((world["file"].parent / "last_run.json").read_text())["error"] == "PermissionError"
    assert not (world["led"] / "views/chain.jsonl").exists()

    def leaky(store, account):
        raise RuntimeError(f"账户 {account} 持有 31400 股")              # 异常消息里带着内容
    rc, st = go(diagnose=leaky)
    blob = json.dumps(st, ensure_ascii=False) + (world["file"].parent / "last_run.json").read_text()
    assert rc == 3 and st["error"] == "RuntimeError" and not leaked("31400", blob.encode("utf-8")) and ACCOUNT not in blob


def test_default_wiring_calls_the_inner_diagnose_not_the_route(world, monkeypatch):
    from quantmind.v2.api import holdings as hapi
    seen = []

    def inner(store, account, date, factory):
        seen.append((type(store).__name__, account, date, factory))
        return fake_diagnose(store, account)

    def route(*a, **k):
        raise AssertionError("批处理不调用路由函数（W13.1）")
    monkeypatch.setattr(hapi, "_diagnose", inner)
    monkeypatch.setattr(hapi, "diagnosis", route)
    monkeypatch.setattr(hapi, "get_deps_factory", lambda: "factory")
    rc, st = task.run(clock=lambda: NOW)
    assert rc == 0 and seen == [("ReadOnlyStore", ACCOUNT, None, "factory")]
    assert [r["page"] for r in vw.view_chain(world["led"]).read()] == ["diagnosis_ratio"]          # 没有 diagnosis 事件


# ---------------------------------------------------------------------------- 只读
def test_store_is_opened_read_only(world, db, make_ref):
    before = db.read_bytes()
    s = ReadOnlyStore(db, refdata=make_ref())
    assert [a["name"] for a in s.list_accounts()] == [ACCOUNT] and len(s.list_lots(ACCOUNT)) == 3
    with pytest.raises(ReadOnlyError):
        s.create_account("新账户", "均衡")
    with pytest.raises(ReadOnlyError):
        s.add_lot(ACCOUNT, ticker="600000.SH", buy_date="2026-10-13", shares=100, price=10.0)
    with s._conn() as c, pytest.raises(sqlite3.OperationalError):
        c.execute("DELETE FROM accounts")
    with s._conn() as c, pytest.raises(sqlite3.OperationalError):
        c.execute("PRAGMA user_version = 99")
    assert db.read_bytes() == before
    with pytest.raises(FileNotFoundError):
        ReadOnlyStore(db.parent / "nope.sqlite")
    assert not (db.parent / "nope.sqlite").exists() and sorted(x.name for x in db.parent.iterdir()) == ["holdings.sqlite"]


def test_old_schema_is_not_migrated(world, db):
    c = sqlite3.connect(db)
    c.execute("PRAGMA user_version = 1")                                 # 假装这是一个旧版本的库
    c.commit()
    c.close()
    before = db.read_bytes()
    rc, st = go()
    assert rc == 3 and st["error"] == "ReadOnlyError" and not world["file"].exists() and db.read_bytes() == before


def test_missing_store_no_account_and_ambiguous_account(world, db, monkeypatch, make_ref):
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(db.parent / "absent.sqlite"))
    rc, st = go()
    doc = json.loads(world["file"].read_bytes())
    assert rc == 0 and (doc["status"], doc["data"], doc["as_of"]) == ("missing", None, None) and "尚未创建" in doc["reason"]
    assert not (db.parent / "absent.sqlite").exists()
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(db))
    HoldingsStore(db, refdata=make_ref()).create_account("第二个账户", "均衡")
    rc, st = go()
    assert rc == 2 and "不止一个账户" in st["reason"] and ACCOUNT not in st["reason"] and "第二个" not in st["reason"]
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_ACCOUNT", ACCOUNT)
    assert go()[0] == 0 and json.loads(world["file"].read_bytes())["status"] == "ok"
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_ACCOUNT", "没有这个账户")
    rc, st = go()
    assert rc == 2 and "没有这个账户" not in st["reason"]
    empty = db.parent / "empty.sqlite"
    HoldingsStore(empty, refdata=make_ref())
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(empty))
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_ACCOUNT")
    assert go()[0] == 0 and json.loads(world["file"].read_bytes())["status"] == "missing"


# ---------------------------------------------------------------------------- 白名单本身
def _page(**row):
    r = {"ticker": "600000.SH", "name": "浦发银行", "weight_pct": 12.5, "holding_days": 3, "action": "坚定持有", "rules": ["R2_ma_break"]} | row
    return {"as_of": AS_OF, "whitelist": "hr-2", "holdings": [r]}


def test_whitelist_is_exact():
    assert ratio.WHITELIST == "hr-2" and ratio.PAGE_KEYS == ("as_of", "whitelist", "holdings")
    assert ratio.ROW_KEYS == ("ticker", "name", "weight_pct", "holding_days", "action", "rules")
    ratio.check_page(_page(), ("坚定持有",))
    ratio.check_page(_page(rules=[]), ("坚定持有",))
    bad = [_page() | {"account": "x"}, {k: v for k, v in _page().items() if k != "whitelist"}, _page() | {"whitelist": "hr-1"}, _page() | {"as_of": "20261023"},
           _page(rules=None), _page(rules="R2_ma_break"), _page(rules=["R2"]), _page(rules=["R2_ma_break", "R2_ma_break"]), _page(rules=[1]),
           _page(rules=["R1_atr_stop 跌破摊薄成本 27.18"]), _page(rules=["r2_ma_break"]), _page(rules=[f"R{i}_x" for i in range(21)]),
           _page(ticker="600000"), _page(ticker="AAPL"), _page(name=5), _page(name="长" * 41), _page(weight_pct=101.0), _page(weight_pct=-0.1),
           _page(weight_pct=12.34), _page(weight_pct=12), _page(weight_pct=True), _page(holding_days=-1), _page(holding_days=1.5), _page(holding_days=True),
           _page(action=""), _page(action=None), _page(name="成本 30万元"), _page(action="x" * 21)]
    for extra in ("shares", "market_value", "cost", "unrealized_pct", "decision_item_id", "note", "price_levels", "triggered_rules"):
        p = _page()
        p["holdings"][0][extra] = 1
        bad.append(p)
    p = _page()
    p["holdings"].append(dict(p["holdings"][0]))                         # 同一个代码两行
    bad.append(p)
    for b in bad:
        with pytest.raises(ratio.RatioError):
            ratio.check_page(b)
    with pytest.raises(ratio.RatioError):
        ratio.check_page(_page(action="清仓跑路"), ("坚定持有", "止损卖出"))   # 不在诊断的动作集合里
    for junk in (None, [], {"holdings": None}, {"as_of": AS_OF, "holdings": [None]}):
        with pytest.raises((ratio.RatioError, AttributeError)):
            ratio.build_page(junk)


def test_weight_rule():
    def diag(mvs, cap=None):
        return {"as_of": AS_OF, "account": {"capital": cap}, "holdings": [
            {"ticker": f"60000{i}.SH", "name": "n", "action": "坚定持有", "position": {"market_value": m, "holding_days": 1, "weight": 0.99}} for i, m in enumerate(mvs)]}
    w = [r["weight_pct"] for r in ratio.build_page(diag([300.0, 100.0, 100.0]))["holdings"]]
    assert w == [60.0, 20.0, 20.0]
    assert [r["weight_pct"] for r in ratio.build_page(diag([300.0, 100.0, 100.0], cap=1e9))["holdings"]] == w        # 本金不进分母：从占比推不出账户规模
    assert [r["weight_pct"] for r in ratio.build_page(diag([1.0, 2.0]))["holdings"]] == [33.3, 66.7]
    assert [r["weight_pct"] for r in ratio.build_page(diag([None, 0.0, -5.0, float("nan"), "100", True]))["holdings"]] == [None] * 6
    assert [r["weight_pct"] for r in ratio.build_page(diag([50.0, None]))["holdings"]] == [100.0, None]
    assert ratio.build_page(diag([]))["holdings"] == []


# ---------------------------------------------------------------------------- 汇总、静态检查
def test_views_summary_counts_batch_events_apart(tmp_path):
    cal = Calendar(["2026-11-06", "2026-11-09", "2026-11-10"])
    D = "2026-11-06"
    clk = [cal.result_visible_at(D).astimezone(UTC).replace(hour=0)]
    c = Chain(tmp_path / "v", lambda: clk[0])
    c.append({"kind": "view", "key": "a", "page": "diagnosis", "decision_date": D, "digest": "a" * 64})
    c.append({"kind": "view", "key": "b", "page": "diagnosis_ratio", "decision_date": D, "digest": "b" * 64})
    clk[0] = cal.result_visible_at(D)
    c.append({"kind": "view", "key": "c", "page": "premarket", "decision_date": D, "digest": "c" * 64})
    c.append({"kind": "view", "key": "d", "page": "diagnosis_ratio", "decision_date": D, "digest": "d" * 64})      # 按需重算，在结果可见之后（W14.2）
    s = vw.summary(c.read(), cal)
    assert s["n_views"] == 4 and s["by_page"] == {"diagnosis": 1, "diagnosis_ratio": 2, "premarket": 1}
    assert (s["before_result_visible"], s["after_result_visible"], s["batch_views"]) == (1, 1, 2)      # 前、后只数接口页面
    assert vw.BATCH_PAGES == ("diagnosis_ratio", "holdings_actions") and not set(vw.BATCH_PAGES) & set(vw.PAGES)      # 后者：D1 事后改动 30.1


def test_only_the_task_touches_the_holdings_store():
    def imports(rel):
        return [x.strip() for x in (REPO / rel).read_text(encoding="utf-8").splitlines() if x.strip().startswith(("import ", "from "))]
    pkg = "quantmind/v2/mobile_holdings"
    for light in ("__init__.py", "ratio.py", "__main__.py"):
        assert not any("holdings.store" in x or "store_ro" in x or "api" in x.split() for x in imports(f"{pkg}/{light}")), light
    assert any("holdings.store" in x for x in imports(f"{pkg}/store_ro.py"))
    for d in ("quantmind/v2/mobile_gw", "quantmind/v2/mobile_export", "quantmind/v2/decision_ledger"):
        for p in sorted((REPO / d).glob("*.py")):
            text = p.read_text(encoding="utf-8")
            for bad in ("holdings.store", "store_ro", "mobile_holdings"):
                assert bad not in text, (p.name, bad)
    code = ("import sys\nimport quantmind.v2.mobile_gw.app\n"
            "bad=[m for m in sys.modules if m.startswith(('quantmind.v2.holdings','quantmind.v2.api','pandas','fastapi','sqlite3','quantmind.v2.exits'))]\nprint(bad)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO, env={"PATH": os.environ["PATH"], "PYTHONPATH": str(REPO),
                                                                                                   "PYTHONDONTWRITEBYTECODE": "1"})
    assert r.returncode == 0 and r.stdout.strip() == "[]", r.stdout + r.stderr[-300:]       # 网关进程不加载持仓库、接口层、pandas


# ---------------------------------------------------------------------------- 包装脚本和单元文件（只写不装）
def test_wrapper_script_is_off_by_default_and_passes_no_account_on_the_command_line(tmp_path):
    script = REPO / "scripts/v2/mobile_holdings.sh"
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "QM_LOCK_DIR": str(tmp_path / "locks"), "QM_RUN_UNIT": str(tmp_path / "nope.sh")}
    (tmp_path / "home").mkdir()
    r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "disabled" in r.stdout and not (tmp_path / "locks").exists() and list((tmp_path / "home").iterdir()) == []
    fake = tmp_path / "run_unit.sh"                                       # 假的运行器：只把收到的参数记下来
    fake.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$QM_FAKE_OUT"\nexit 0\n')
    env |= {"QM_MOBILE_HOLDINGS": "1", "QM_RUN_UNIT": str(fake), "QM_FAKE_OUT": str(tmp_path / "args.txt"), "QM_MOBILE_HOLDINGS_DIR": "/dev/shm/x",
            "QM_MOBILE_HOLDINGS_ACCOUNT": "金丝雀账户甲", "QM_DECISION_VIEW_LOG": "1"}
    r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    args = (tmp_path / "args.txt").read_text().splitlines()
    assert r.returncode == 0 and "--no-lock" not in args and args[args.index("--mem") + 1] == "1200M"          # 重任务：拿全局锁，有上限
    assert "QM_MOBILE_HOLDINGS=1" in args and "QM_DECISION_VIEW_LOG=1" in args and "QM_MOBILE_HOLDINGS_DIR=/dev/shm/x" in args
    assert args[-3:] == ["-m", "quantmind.v2.mobile_holdings", "run"] and "金丝雀账户甲" not in r.stdout + r.stderr
    text = "\n".join(x for x in script.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("#"))
    for bad in ("crontab", "systemctl", "rm ", "kill", "curl", "personal"):
        assert bad not in text, bad


def test_unit_files_are_not_installed_by_the_install_script():
    d = REPO / "deploy/mobile"
    svc, tim = (d / "qmm-holdings.service").read_text(encoding="utf-8"), (d / "qmm-holdings.timer").read_text(encoding="utf-8")
    assert "Type=oneshot" in svc and "qmv2-integration/scripts/v2/mobile_holdings.sh" in svc and "EnvironmentFile=-%h/.config/qmm/holdings.env" in svc
    assert "QM_MOBILE_HOLDINGS=1" not in "\n".join(x for x in svc.splitlines() if not x.startswith("#"))      # 开关不写死在单元里
    assert "OnBootSec=" in tim and "Unit=qmm-holdings.service" in tim
    assert "holdings" not in (d / "install.sh").read_text(encoding="utf-8")
    for doc in ("docs/v2/mobile_holdings.md", "docs/v2/mobile_gateway.md"):
        assert "holdings_ratio.json" in (REPO / doc).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------- APP-B6（Judge B5 的 C3：变异 M05）
@pytest.mark.parametrize("exc", ["ChainError", "OSError"])
def test_b6_view_chain_that_cannot_be_written_means_nothing_is_published(world, monkeypatch, exc):
    """W19.2 第 6 条：链写不进（不是“同一版本已经记过”）就不发布这一版，不留下“手机上有、链上没有”的情形。"""
    from quantmind.v2.decision_ledger import chain as chain_mod

    def broken(self, event, **kw):
        raise chain_mod.ChainError("写不进") if exc == "ChainError" else OSError(28, "No space left on device")
    monkeypatch.setattr(chain_mod.Chain, "append", broken)
    rc, st = go()
    assert rc == 3 and st == {"status": "failed", "published": False, "error": exc}
    assert not world["file"].exists()
    assert json.loads((world["file"].parent / "last_run.json").read_text())["published"] is False


# ---------------------------------------------------------------------------- APP-B7：规则编号只认已登记的（W22）
def test_b7_rule_ids_must_be_registered_and_carry_no_digits_beyond_the_rule_number(world):
    from quantmind.v2.exits.rules import RULES
    ids = frozenset(RULES)
    assert task._rule_ids() == ids and "R3b_tp_ladder" in ids
    ratio.check_page(_page(rules=sorted(ids)[:5]), ("坚定持有",), ids)
    for bad in (["R1_atr_stop_11_8765"], ["R1_cost_123457"], ["R7_made_up"], ["R2_ma_break", "R9_not_there"], ["R12_x"]):
        with pytest.raises(ratio.RatioError):
            ratio.check_page(_page(rules=bad), ("坚定持有",), ids)
    def smuggle(store, account):
        d = fake_diagnose(store, account)
        d["holdings"][0]["triggered_rules"] = ["R1_atr_stop_31400"]
        return d
    rc, st = go(diagnose=smuggle)
    assert rc == 3 and st["published"] is False and not world["file"].exists()
    def unknown(store, account):
        d = fake_diagnose(store, account)
        d["holdings"][1]["triggered_rules"] = ["R7_made_up"]
        return d
    assert go(diagnose=unknown)[0] == 3 and not world["file"].exists()


def test_b7_rule_id_shape_alone_refuses_extra_digits():
    """W22 的第二层：即使不给登记表（只查形状），编号里也不许再有数字。"""
    for bad in (["R1_cost_123457"], ["R1_atr_stop_11_8765"], ["R12_x"]):
        with pytest.raises(ratio.RatioError):
            ratio.check_page(_page(rules=bad), ("坚定持有",))
    ratio.check_page(_page(rules=["R3b_tp_ladder", "R8_regime_derisk"]), ("坚定持有",))
