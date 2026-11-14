"""V2 D1 增补 V：页面旁路事件。

全部用临时目录和替身：账本在 tmp_path，持仓库路径指到 tmp_path，诊断和计划都是合成结果。
挂了文件审计钩子，每个测试结束都确认没有打开过个人目录。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from quantmind.v2.api import holdings as hapi
from quantmind.v2.api import include
from quantmind.v2.api import postmarket as post_api
from quantmind.v2.api import premarket as pm_api
from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.__main__ import main as cli
from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.freeze import make_item
from quantmind.v2.decision_ledger.privacy import find_violation
from quantmind.v2.decision_ledger.timing import CST, Calendar, close_of, iso

REPO = Path(__file__).resolve().parents[2]
DAYS = [str(d.date()) for d in pd.bdate_range("2026-10-01", "2027-04-30")]
D = "2026-11-06"
# 文本秘密：每个都含十六进制以外的字符，不会和链里的 digest、hash 撞上
SECRET = ["600519.SH", "贵州茅台", "987654.32", "我的账户"]
# 股数、本金只能是数字，按独立的数查：前后不能紧挨字母、数字或小数点。引号不排除，所以 "1234"、"本金200000" 这类字符串也算泄露。
# 原来按子串查，链里随机十六进制碰巧含 1234 时会误报（Judge 复核 r3，约每次全量 1–2%）；
# 64 位十六进制串里的 1234 至少有一侧紧挨十六进制字符，排除字母数字就够了（Judge 用约 200 万个随机串实测误报 0）。
SECRET_NUMBERS = ("1234", "200000")


def _leaked_number(raw: str, n: str) -> bool:
    return re.search(rf'(?<![0-9A-Za-z.]){n}(?:\.0+)?(?![0-9A-Za-z.])', raw) is not None
_touched: list = []


def _audit(ev, args):
    if ev in ("open", "os.mkdir", "os.listdir", "sqlite3.connect") and args and ".local/share/quantmind" in str(args[0]):
        _touched.append(str(args[0]))


sys.addaudithook(_audit)


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(tmp_path / "替身" / "h.sqlite"))
    monkeypatch.setattr(Calendar, "load", classmethod(lambda c, lake=None: Calendar(DAYS)))
    yield
    assert _touched == []


@pytest.fixture
def cal():
    return Calendar(DAYS)


@pytest.fixture
def vc(tmp_path):
    return Chain(tmp_path / "led" / "views")


def rows(c):
    return c.read()


def diag(pct=-0.23):
    h = {"ticker": "600519.SH", "name": "贵州茅台", "action": "止损卖出", "reason": "浮亏", "triggered_rules": ["R1"], "rules": [],
         "suggested_shares": 1234, "position": {"shares": 1234, "market_value": 987654.32, "unrealized_pct": pct}}
    return {"as_of": D, "account": {"name": "我的账户"}, "summary": {"止损卖出": 1}, "holdings": [h, h | {"ticker": "000001.SZ", "name": "平安银行", "action": "坚定持有"}]}


def plan_out(capital=None, rows_=True):
    d = diag()
    return {"as_of": D, "capital": capital, "regime": {"state": "x"}, "holdings": {"rows": copy.deepcopy(d["holdings"]) if rows_ else [], "market_value": 987654.32},
            "candidates": {"rows": []}}


@pytest.fixture
def api(monkeypatch):
    """三个真实路由，数据源全换成替身。不经过持仓库。"""
    app = FastAPI()
    include(app, hapi.router)
    include(app, pm_api.router)
    include(app, post_api.router)
    app.dependency_overrides[hapi.get_store_ro] = lambda: object()
    app.dependency_overrides[hapi.get_deps_factory] = lambda: None
    app.state.diag = diag()
    monkeypatch.setattr(hapi, "_diagnose", lambda store, account, date, factory: copy.deepcopy(app.state.diag))

    class Inp:
        scores, regime, as_of = 1, 1, pd.Timestamp(D)
    monkeypatch.setattr("quantmind.v2.premarket.build.build_plan", lambda inp, **k: plan_out(k.get("capital")))
    app.dependency_overrides[pm_api.get_inputs_dep] = lambda: (lambda d: Inp)
    app.dependency_overrides[pm_api.get_account_diag_dep] = lambda: (lambda a, d: ({"id": 1, "name": "我的账户", "capital": 200000.0}, app.state.diag, None))

    class Deps:
        fingerprint_fn = None
    app.dependency_overrides[post_api.get_deps] = lambda: Deps
    monkeypatch.setattr(post_api, "_date", lambda deps, date: pd.Timestamp(D))
    app.state.post_n = 1
    monkeypatch.setattr("quantmind.v2.postmarket.review.full_review",
                        lambda deps, d, account: {"as_of": D, "attribution": {"pnl": 987654.32}, "watch": {"holdings": {"n_holdings": app.state.post_n}}}
                        if account else {"as_of": D})
    return TestClient(app)


PM = f"/api/v2/premarket/{D}"
DG = "/api/v2/holdings/diagnosis"
PS = f"/api/v2/postmarket/{D}"


# ---------------------------------------------------------------------------- 开关
def test_off_by_default_no_file_no_field(api, monkeypatch, tmp_path):
    monkeypatch.delenv("QM_DECISION_VIEW_LOG")
    r = api.get(DG, params={"account": "a"})
    assert r.status_code == 200 and "view" not in r.json() and "decision_item_id" not in r.json()["holdings"][0]
    assert api.get(PM, params={"account": "a"}).status_code == 200
    assert not (tmp_path / "led").exists()


@pytest.mark.parametrize("v", ["0", "", "true", "yes"])
def test_only_exact_one_enables(api, monkeypatch, tmp_path, v):
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", v)
    api.get(DG, params={"account": "a"})
    assert not (tmp_path / "led").exists()


# ---------------------------------------------------------------------------- 四个页面
@pytest.mark.parametrize(("url", "params", "page"), [(PM, {"account": "a"}, "premarket"), (DG, {"account": "a"}, "diagnosis"), (f"{DG}/600519.SH", {"account": "a"}, "diagnosis_ticker"),
                                                     (PS, {"account": "a"}, "postmarket")])
def test_each_page_writes_one_event(api, vc, url, params, page):
    r = api.get(url, params=params)
    assert r.status_code == 200
    ev = rows(vc)
    assert [(e["kind"], e["page"], e["decision_date"]) for e in ev] == [("view", page, D)]
    assert r.json()["view"] == {"digest": ev[0]["digest"], "page": page, "decision_date": D}


def test_capital_header_only_writes_nothing(api, tmp_path, monkeypatch):
    """只带本金头：页面 = 公开计划 + 本金。Fable 验收在这条路径上反推出了本金。"""
    monkeypatch.setattr("quantmind.v2.premarket.build.build_plan", lambda inp, **k: plan_out(k.get("capital"), rows_=False))
    r = api.get(PM, headers={"X-QM-Capital": "200000"})
    assert r.status_code == 200 and "view" not in r.json()
    assert not (tmp_path / "led").exists()


def test_account_without_holdings_writes_nothing(api, tmp_path, monkeypatch):
    monkeypatch.setattr("quantmind.v2.premarket.build.build_plan", lambda inp, **k: plan_out(200000.0, rows_=False))
    r = api.get(PM, params={"account": "a"})
    assert r.status_code == 200 and "view" not in r.json()
    assert not (tmp_path / "led").exists()


@pytest.mark.parametrize("url", [PM, PS])
def test_public_pages_write_nothing(api, tmp_path, url):
    r = api.get(url)
    assert r.status_code == 200 and "view" not in r.json()
    assert not (tmp_path / "led").exists()


def test_diagnosis_without_holdings_writes_nothing(api, tmp_path):
    api.app.state.diag = {**diag(), "holdings": []}
    r = api.get(DG, params={"account": "a"})
    assert r.status_code == 200 and "view" not in r.json()
    assert not (tmp_path / "led").exists()


@pytest.mark.parametrize("n", [0, None, "1", True, -1])
def test_postmarket_without_holdings_writes_nothing(api, tmp_path, n):
    """为 0、缺失或判断不了都不记。"""
    api.app.state.post_n = n
    r = api.get(PS, params={"account": "a"})
    assert r.status_code == 200 and "view" not in r.json()
    assert not (tmp_path / "led").exists()


def test_postmarket_with_holdings_writes(api, vc):
    api.app.state.post_n = 3
    assert "view" in api.get(PS, params={"account": "a"}).json()


def test_error_page_writes_nothing(api, tmp_path, monkeypatch):
    from fastapi import HTTPException

    def boom(*a):
        raise HTTPException(404, "没有这个账户")
    monkeypatch.setattr(hapi, "_diagnose", boom)
    assert api.get(DG, params={"account": "a"}).status_code == 404
    assert not (tmp_path / "led").exists()


# ---------------------------------------------------------------------------- 内容
ALLOWED = {"schema", "kind", "key", "page", "decision_date", "digest", "seq", "recorded_at", "prev_hash", "hash"}


def test_event_fields_are_a_whitelist(api, vc):
    for u in (PM, DG, PS):
        api.get(u, params={"account": "a"})
    for e in rows(vc):
        assert set(e) == ALLOWED


def test_no_content_reaches_disk(api, tmp_path):
    for u in (PM, DG, f"{DG}/600519.SH", PS):
        api.get(u, params={"account": "a"})
    d = tmp_path / "led" / "views"
    raw = "".join(p.read_text(encoding="utf-8") for p in d.iterdir() if p.is_file() and p.name != ".salt")
    for s in SECRET:
        assert s not in raw
    for n in SECRET_NUMBERS:
        assert not _leaked_number(raw, n)
    assert find_violation([json.loads(x) for x in (d / "chain.jsonl").read_text(encoding="utf-8").splitlines()]) is None


def test_secret_check_cannot_collide_with_hex():
    """文本秘密都含非十六进制字符；数值检查不把十六进制里的数字当泄露，但抓得到真的数值。"""
    assert all(set(s.lower()) - set("0123456789abcdef") for s in SECRET)
    hexy = '{"digest":"ab1234cd200000ef","hash":"1234' + "0" * 60 + '","seq":3}'
    assert not any(_leaked_number(hexy, n) for n in SECRET_NUMBERS)
    for leak in ('{"shares":1234}', '{"capital":200000.0}', "[1234, 5]", '{"a": 200000}'):
        assert any(_leaked_number(leak, n) for n in SECRET_NUMBERS), leak
    # 字符串形式的泄露也要报：紧挨引号不能当成没泄露
    for leak in ('{"s":"1234"}', '{"s":"1234 股"}', '{"s":"股数 1234"}', '{"s":"本金200000"}', '{"s":"本金 200000"}', '{"s":"x=1234"}'):
        assert any(_leaked_number(leak, n) for n in SECRET_NUMBERS), leak
    # 十六进制串以 1234 结尾、以 1234 开头、1234 在中间，都不报（前向、后向排除都要守住）
    for hx in ('{"digest":"' + "a" * 60 + '1234"}', '{"digest":"1234' + "f" * 60 + '"}', '{"h":"ab1234cd"}', '{"h":"cd200000"}', '{"h":"200000ab"}'):
        assert not any(_leaked_number(hx, n) for n in SECRET_NUMBERS), hx
    assert not _leaked_number('{"n":12345}', "1234") and not _leaked_number('{"p":1234.5}', "1234")


def test_same_page_twice_one_event(api, vc):
    a = api.get(DG, params={"account": "a"}).json()
    b = api.get(DG, params={"account": "a"}).json()
    assert a == b and len(rows(vc)) == 1


def test_changed_page_new_event(api, vc):
    api.get(DG, params={"account": "a"})
    api.app.state.diag = diag(-0.24)
    api.get(DG, params={"account": "a"})
    ev = rows(vc)
    assert len(ev) == 2 and ev[0]["digest"] != ev[1]["digest"]


def test_digest_reproducible_from_saved_response(api, vc):
    """保存响应、再经 JSON 来回：复算的摘要和链上一样。"""
    for u in (PM, DG, f"{DG}/600519.SH", PS):
        j = json.loads(api.get(u, params={"account": "a"}).text)
        assert vw.check_page(rows(vc), j)["digest"] == j["view"]["digest"]


def test_cached_postmarket_object_is_not_mutated():
    res = {"as_of": D}
    assert "view" in vw.stamp("postmarket", D, res) and "view" not in res


# ---------------------------------------------------------------------------- 固定向量（openssl 独立算出）
SALT = bytes(range(32))
VEC_PAYLOAD = {"b": 1, "a": "中", "view": {"x": 1}, "c": [{"decision_item_id": "旧", "d": 2.5}]}
VEC_BODY = '{"a":"中","b":1,"c":[{"d":2.5}]}'.encode()
VEC_DIGEST = "41b4ac463e9d93dfdc6112510b8307d932f8adfbd7dfd50e842a33ddb3b9dedf"
VEC_ROW = "feac6f16feeffe5c6c9cd192486bf5d1205bc8e63d642b1892be0ef26c603f63"


def test_canonical_bytes_fixed_vector():
    """键排序、中文不转义、去掉本模块的字段。"""
    assert vw.page_bytes(VEC_PAYLOAD) == VEC_BODY


def test_hmac_fixed_vector():
    assert vw.page_digest(SALT, VEC_BODY) == VEC_DIGEST
    assert vw.row_id(SALT, VEC_DIGEST, VEC_BODY, "600519.SH", "止损卖出") == f"pv:{VEC_DIGEST[:16]}:{VEC_ROW[:16]}"


def _set_salt(salt=SALT, mode=0o600):
    p = vw.salt_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(salt)
    os.chmod(p, mode)
    return p


def test_stamp_uses_salt_fixed_vector(vc):
    _set_salt()
    assert vw.stamp("diagnosis", D, dict(VEC_PAYLOAD))["view"]["digest"] == VEC_DIGEST
    assert rows(vc)[0]["digest"] == VEC_DIGEST


def test_same_digest_on_two_pages_is_two_events(vc):
    """唯一键含 page：同一内容出现在两种页面，各记一条。"""
    _set_salt()
    vw.stamp("diagnosis", D, {"x": 1})
    vw.stamp("postmarket", D, {"x": 1})
    assert [e["page"] for e in rows(vc)] == ["diagnosis", "postmarket"]


# ---------------------------------------------------------------------------- 盐
def test_salt_created_0600_32_bytes_with_local_gitignore(api):
    api.get(DG, params={"account": "a"})
    p = vw.salt_path()
    assert (p.stat().st_mode & 0o777) == 0o600 and len(p.read_bytes()) == 32
    assert (p.parent / ".gitignore").read_text(encoding="utf-8") == "*\n"
    assert not list(p.parent.glob(".salt.*"))


def test_salt_is_stable_across_requests(api):
    api.get(DG, params={"account": "a"})
    a = vw.load_salt()
    api.app.state.diag = diag(-0.24)
    api.get(DG, params={"account": "a"})
    assert vw.load_salt() == a


def test_salt_never_reaches_chain_status_or_stdout(api, tmp_path, cal, capsys):
    from quantmind.v2.decision_ledger.__main__ import write_status
    j = api.get(DG, params={"account": "a"}).json()
    h = vw.load_salt().hex()
    root = tmp_path / "led"
    write_status(root, Chain(root), cal, D, None)
    f = tmp_path / "p.json"
    f.write_text(json.dumps(j), encoding="utf-8")
    cli(["views"])
    cli(["view-check", "--file", str(f)])
    cli(["verify"])
    out = capsys.readouterr()
    assert h not in out.out + out.err
    for p in root.rglob("*"):
        if p.is_file() and p.name != ".salt":
            assert h not in p.read_bytes().hex() and h not in p.read_text(encoding="utf-8", errors="ignore")


def test_plain_sha256_of_page_is_not_on_the_chain(api, vc):
    """反推攻击：拿猜出的页面算裸 sha256，链上查不到；没有盐也算不出。"""
    j = api.get(DG, params={"account": "a"}).json()
    body = vw.page_bytes(j)
    assert hashlib.sha256(body).hexdigest() != rows(vc)[0]["digest"]
    assert vw.page_digest(b"\0" * 32, body) != rows(vc)[0]["digest"]
    assert vw.page_digest(vw.load_salt(), body) == rows(vc)[0]["digest"]


@pytest.mark.parametrize(("salt", "mode"), [(SALT, 0o644), (SALT, 0o640), (b"short", 0o600)])
def test_bad_salt_skips_event_page_still_fine(api, vc, salt, mode):
    _set_salt(salt, mode)
    r = api.get(DG, params={"account": "a"})
    assert r.status_code == 200 and "view" not in r.json() and "decision_item_id" not in r.json()["holdings"][0]
    assert not vc.path.exists()


def test_view_check_never_creates_salt(api, tmp_path, capsys):
    j = api.get(DG, params={"account": "a"}).json()
    f = tmp_path / "p.json"
    f.write_text(json.dumps(j), encoding="utf-8")
    vw.salt_path().unlink()
    assert cli(["view-check", "--file", str(f)]) == 2
    assert not vw.salt_path().exists()


def test_view_check_with_new_salt_finds_nothing(api, tmp_path, capsys):
    """盐丢了：旧事件验证不了，这是有意的取舍。链本身还能校验。"""
    j = api.get(DG, params={"account": "a"}).json()
    f = tmp_path / "p.json"
    f.write_text(json.dumps(j), encoding="utf-8")
    vw.salt_path().write_bytes(b"\1" * 32)
    assert cli(["view-check", "--file", str(f)]) == 1
    assert cli(["verify"]) == 0


def test_view_check_js_resaved_json_does_not_match(api, tmp_path, capsys):
    """C1：JSON.stringify 把 1.0 写成 1，摘要对不上；原始响应对得上。"""
    r = api.get(PS, params={"account": "a"})
    assert 'pnl":987654.32' in r.text
    api.app.state.diag = {**diag(), "x": 1.0}
    r = api.get(DG, params={"account": "a"})
    f = tmp_path / "raw.json"
    f.write_text(r.text, encoding="utf-8")
    assert cli(["view-check", "--file", str(f)]) == 0
    j = json.loads(r.text)
    j["x"] = 1                                                       # JS 转存的效果
    f.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
    assert cli(["view-check", "--file", str(f)]) == 1


def test_two_processes_create_salt_once(tmp_path):
    code = ("import sys\nfrom pathlib import Path\nfrom quantmind.v2.decision_ledger.views import load_salt\n"
            "print(load_salt(Path(sys.argv[1]), create=True).hex())")
    env = {**os.environ, "PYTHONPATH": "."}
    root = tmp_path / "race"
    ps = [subprocess.Popen([sys.executable, "-c", code, str(root)], cwd=REPO, env=env, stdout=subprocess.PIPE, text=True) for _ in range(4)]
    out = {p.communicate(timeout=60)[0].strip() for p in ps}
    assert len(out) == 1 and len(next(iter(out))) == 64


def _backup_paths() -> list[str]:
    """用 bash 解析 backup_to_external.sh 的 PATHS 数组，不靠文本搜索。"""
    src = (REPO / "scripts/backup_to_external.sh").read_text(encoding="utf-8")
    block = src[src.index("PATHS=("):]
    block = block[:block.index("\n)") + 2]
    r = subprocess.run(["bash", "-c", block + '\nprintf "%s\\n" "${PATHS[@]}"'], capture_output=True, text=True, check=True)
    return [x for x in r.stdout.splitlines() if x]


def test_repo_ignores_salt_and_backup_skips_ledger():
    assert "decision_ledger/views/.salt" in (REPO / ".gitignore").read_text(encoding="utf-8")
    paths = _backup_paths()
    assert len(paths) >= 5 and "data/lake" in paths
    assert not [x for x in paths if x.rstrip("/").startswith(("data/line_a_v2", "data/line_a_v2/")) or "data/line_a_v2".startswith(x.rstrip("/") + "/") or x.rstrip("/") == "data"]


# ---------------------------------------------------------------------------- 盐状态
def test_salt_status_reports_attributes_not_content(api, tmp_path):
    assert vw.salt_status() == {"exists": False, "mode": None, "mode_ok": None, "length_ok": None}
    api.get(DG, params={"account": "a"})
    st = vw.salt_status()
    assert st == {"exists": True, "mode": "0600", "mode_ok": True, "length_ok": True}
    assert vw.load_salt().hex() not in json.dumps(st)
    os.chmod(vw.salt_path(), 0o644)
    assert vw.salt_status()["mode_ok"] is False and vw.salt_status()["mode"] == "0644"
    vw.salt_path().write_bytes(b"x")
    assert vw.salt_status()["length_ok"] is False


def test_salt_status_does_not_read_content(api, monkeypatch):
    api.get(DG, params={"account": "a"})
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(AssertionError("不该读内容")))
    assert vw.salt_status()["exists"] is True


def test_weak_salt_is_accepted_documented_limit(vc):
    """局限：load_salt 只查属性，不查内容。全零也能用。"""
    _set_salt(b"\0" * 32)
    assert vw.load_salt() == b"\0" * 32


def test_status_json_has_salt_status(api, tmp_path, cal):
    from quantmind.v2.decision_ledger.__main__ import write_status
    api.get(DG, params={"account": "a"})
    root = tmp_path / "led"
    st = write_status(root, Chain(root), cal, D, None)
    assert st["views"]["salt"]["exists"] is True and vw.load_salt().hex() not in json.dumps(st)


# ---------------------------------------------------------------------------- 重试
def _busy_n(monkeypatch, n):
    """前 n 次 append 抛 ChainBusyError，之后照常。返回调用记录。"""
    from quantmind.v2.decision_ledger.chain import ChainBusyError
    real = Chain.append
    calls = []

    def fake(self, ev, **k):
        calls.append(k.get("block"))
        if len(calls) <= n:
            raise ChainBusyError("x")
        return real(self, ev, **k)
    monkeypatch.setattr(Chain, "append", fake)
    return calls


def test_retry_succeeds_after_busy(api, vc, monkeypatch):
    sleeps = []
    monkeypatch.setattr(vw, "_sleep", sleeps.append)
    calls = _busy_n(monkeypatch, 2)
    j = api.get(DG, params={"account": "a"}).json()
    assert "view" in j and calls == [False, False, False] and len(sleeps) == 2 and len(rows(vc)) == 1


def test_retry_gives_up_after_three_tries(api, vc, monkeypatch):
    sleeps = []
    monkeypatch.setattr(vw, "_sleep", sleeps.append)
    calls = _busy_n(monkeypatch, 99)
    j = api.get(DG, params={"account": "a"}).json()
    assert "view" not in j and "decision_item_id" not in j["holdings"][0]
    assert calls == [False, False, False] and len(sleeps) == 2 and sum(sleeps) <= vw.RETRY_BUDGET


def test_retry_respects_time_budget(api, vc, monkeypatch):
    """预算用完就不再试：时钟跳过 200 ms 时只试两次。"""
    t = iter([0.0, 0.19, 0.25, 0.3, 0.4, 0.5])
    sleeps = []
    monkeypatch.setattr(vw, "_clock", lambda: next(t))
    monkeypatch.setattr(vw, "_sleep", sleeps.append)
    calls = _busy_n(monkeypatch, 99)
    assert "view" not in api.get(DG, params={"account": "a"}).json()
    assert len(calls) == 2 and len(sleeps) == 1 and sleeps[0] <= 0.01 + 1e-9


def test_retry_sleep_total_never_over_budget(monkeypatch):
    from quantmind.v2.decision_ledger.chain import ChainBusyError
    monkeypatch.setattr(vw.random, "uniform", lambda a, b: b)                  # 抖动取最大
    sleeps = []
    monkeypatch.setattr(vw, "_sleep", sleeps.append)

    class Busy:
        def append(self, ev, **k):
            raise ChainBusyError("x")
    with pytest.raises(ChainBusyError):
        vw.append_with_retry(Busy(), {})
    assert len(sleeps) == vw.RETRY_TRIES - 1 and sum(sleeps) <= vw.RETRY_BUDGET


def test_threads_queue_in_process_instead_of_failing():
    """同一进程的线程在进程内排队：同一时刻只有一个线程在写链。不依赖时间余量：替身 append 只占 30 ms，远小于 200 ms 预算。"""
    import threading
    import time
    state = {"active": 0, "max": 0}
    guard = threading.Lock()
    start = threading.Barrier(4)

    class Slow:
        def append(self, ev, **k):
            with guard:
                state["active"] += 1
                state["max"] = max(state["max"], state["active"])
            time.sleep(0.03)
            with guard:
                state["active"] -= 1
            return ev
    out = []

    def go():
        start.wait()
        try:
            vw.append_with_retry(Slow(), {})
            out.append("ok")
        except Exception as e:  # noqa: BLE001
            out.append(type(e).__name__)
    ts = [threading.Thread(target=go) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5)
    assert out == ["ok"] * 4 and state["max"] == 1


def test_in_process_queue_respects_budget(monkeypatch):
    """进程内排队也受 200 ms 预算约束：锁被占着就按时放弃。"""
    import time

    from quantmind.v2.decision_ledger.chain import ChainBusyError
    vw._INPROC.acquire()
    try:
        t = time.monotonic()
        with pytest.raises(ChainBusyError):
            vw.append_with_retry(object(), {})
        assert 0.15 < time.monotonic() - t < 0.5
    finally:
        vw._INPROC.release()


def test_in_process_lock_released_after_error():
    from quantmind.v2.decision_ledger.chain import DuplicateKeyError

    class Dup:
        def append(self, ev, **k):
            raise DuplicateKeyError("k")
    with pytest.raises(DuplicateKeyError):
        vw.append_with_retry(Dup(), {})
    assert vw._INPROC.acquire(timeout=0.01)
    vw._INPROC.release()


def test_duplicate_is_not_retried(monkeypatch):
    from quantmind.v2.decision_ledger.chain import DuplicateKeyError
    n = []

    class Dup:
        def append(self, ev, **k):
            n.append(1)
            raise DuplicateKeyError("k")
    with pytest.raises(DuplicateKeyError):
        vw.append_with_retry(Dup(), {})
    assert n == [1]




# ---------------------------------------------------------------------------- 请求线程不等锁
def test_busy_chain_skips_without_blocking(api, vc):
    import fcntl
    import time
    vc.root.mkdir(parents=True)
    with open(vc.lock_path, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        t = time.monotonic()
        r = api.get(DG, params={"account": "a"})
        took = time.monotonic() - t
        fcntl.flock(lk, fcntl.LOCK_UN)
    assert r.status_code == 200 and "view" not in r.json() and "decision_item_id" not in r.json()["holdings"][0] and took < 1.5
    assert not vc.path.exists()
    assert "view" in api.get(DG, params={"account": "a"}).json()                # 下次再记


def test_blocking_append_still_waits_by_default(vc):
    """命令行的写入不受影响：默认等锁。"""
    import fcntl
    import time

    from quantmind.v2.decision_ledger.chain import ChainBusyError
    vc.root.mkdir(parents=True)
    ev = {"kind": "view", "key": "k", "page": "diagnosis", "decision_date": D, "digest": "a" * 64}
    with open(vc.lock_path, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        with pytest.raises(ChainBusyError):
            vc.append(ev, block=False)
        code = ("from pathlib import Path\nfrom quantmind.v2.decision_ledger.chain import Chain\n"
                f"Chain(Path({str(vc.root)!r})).append({ev!r})\nprint('ok')")
        p = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, env={**os.environ, "PYTHONPATH": "."}, stdout=subprocess.PIPE, text=True)
        time.sleep(1.5)
        assert p.poll() is None
        fcntl.flock(lk, fcntl.LOCK_UN)
    assert p.communicate(timeout=30)[0].strip() == "ok"


# ---------------------------------------------------------------------------- 行编号
def test_same_holding_has_different_id_on_list_and_ticker_page(api):
    """C5：编号属于页面的这一版，不属于这只股票。"""
    a = api.get(DG, params={"account": "a"}).json()["holdings"][0]["decision_item_id"]
    b = api.get(f"{DG}/600519.SH", params={"account": "a"}).json()["holding"]["decision_item_id"]
    assert a != b


def test_rows_get_item_ids(api):
    j = api.get(DG, params={"account": "a"}).json()
    ids = [h["decision_item_id"] for h in j["holdings"]]
    assert len(set(ids)) == 2 and all(vw.ITEM_RE.match(i) for i in ids) and all(i.split(":")[1] == j["view"]["digest"][:16] for i in ids)
    p = api.get(PM, params={"account": "a"}).json()
    assert all(vw.ITEM_RE.match(r["decision_item_id"]) for r in p["holdings"]["rows"])
    assert vw.ITEM_RE.match(api.get(f"{DG}/600519.SH", params={"account": "a"}).json()["holding"]["decision_item_id"])


def test_item_id_stable_for_same_page(api):
    a = api.get(DG, params={"account": "a"}).json()["holdings"][0]["decision_item_id"]
    assert api.get(DG, params={"account": "a"}).json()["holdings"][0]["decision_item_id"] == a


def test_item_id_cannot_be_enumerated_from_ledger(api):
    """只拿账本里的摘要、枚举代码和动作，算不出行编号；有盐和整页原文才行。"""
    j = api.get(DG, params={"account": "a"}).json()
    iid, dg = j["holdings"][0]["decision_item_id"], j["view"]["digest"]
    guess = [hashlib.sha256(x.encode()).hexdigest()[:16] for x in (f"{dg}600519.SH止损卖出", f"row\0{dg}\0600519.SH\0止损卖出", f"{dg}\0600519.SH\0止损卖出")]
    assert iid.split(":")[2] not in guess
    salt = vw.load_salt()
    assert vw.row_id(salt, dg, dg.encode(), "600519.SH", "止损卖出") != iid
    assert vw.row_id(b"x" * 32, dg, vw.page_bytes(j), "600519.SH", "止损卖出") != iid
    assert vw.row_id(salt, dg, vw.page_bytes(j), "600519.SH", "止损卖出") == iid


# ---------------------------------------------------------------------------- 旁路不影响页面
def test_write_failure_returns_page_untouched(api, monkeypatch, tmp_path, caplog):
    def boom(self, ev, **k):
        raise OSError("写不了 987654.32")
    monkeypatch.setattr(Chain, "append", boom)
    with caplog.at_level(logging.WARNING):
        r = api.get(DG, params={"account": "a"})
    j = r.json()
    assert r.status_code == 200 and "view" not in j and "decision_item_id" not in j["holdings"][0]
    assert "OSError" in caplog.text and "987654" not in caplog.text


def test_ledger_dir_under_personal_does_not_break_page(api, monkeypatch, tmp_path):
    monkeypatch.setattr(vw, "PERSONAL", str(tmp_path / "假的个人目录"))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", vw.PERSONAL + "/x")
    r = api.get(DG, params={"account": "a"})
    assert r.status_code == 200 and "view" not in r.json()


def test_non_json_page_does_not_break():
    res = {"x": float("nan")}
    assert vw.stamp("diagnosis", D, res) is res


def test_row_missing_field_leaves_no_partial_ids():
    a, b = {"ticker": "A", "action": "x"}, {"ticker": "B"}
    assert "view" not in vw.stamp("diagnosis", D, {"holdings": [a, b]}, [a, b])
    assert "decision_item_id" not in a


# ---------------------------------------------------------------------------- 用户动作
@pytest.fixture
def item(api):
    return api.get(DG, params={"account": "a"}).json()["holdings"][0]["decision_item_id"]


def test_act_on_personal_item(item, vc, capsys):
    assert cli(["act", "--item", item, "--did", "不照做", "--falsify", "20 日内不跌破 10.5"]) == 0
    r = [e for e in rows(vc) if e["kind"] == "user_action"]
    assert r[0]["item_id"] == item and r[0]["decision_date"] == D and r[0]["act_deadline"].startswith("2026-11-09T15:00")
    assert cli(["verify"]) == 0


def test_personal_action_late_rule_is_clock_based(vc, cal):
    clk = [datetime(2026, 11, 7, 10, tzinfo=CST)]
    c = Chain(vc.root, lambda: clk[0])
    sha = "a" * 64
    c.append({"kind": "view", "key": "k", "page": "diagnosis", "decision_date": D, "digest": sha})
    ev = {"kind": "user_action", "item_id": f"pv:{sha[:16]}:{'b' * 16}", "decision_date": D, "did": "照做", "act_deadline": iso(close_of(cal.next_session(D)))}
    assert c.append(ev)["late"] is False
    clk[0] = close_of("2026-11-09")
    assert c.append(ev)["late"] is True
    assert c.verify(cal)["ok"]


@pytest.mark.parametrize("args", [["--note", "持有五万元"], ["--falsify", "成本 10.5"], ["--note", "买了 1000 股"]])
def test_personal_action_text_gate(item, vc, args):
    n = len(rows(vc))
    assert cli(["act", "--item", item, "--did", "照做", *args]) == 2
    assert len(rows(vc)) == n


def test_unknown_or_malformed_pv_rejected(item, vc):
    n = len(rows(vc))
    for bad in ("pv:" + "0" * 16 + ":" + "0" * 16, "pv:xyz", "pv:" + item.split(":")[1]):
        assert cli(["act", "--item", bad, "--did", "照做"]) == 2
    assert len(rows(vc)) == n


def test_pv_rejected_when_not_deployed(monkeypatch, tmp_path):
    assert cli(["act", "--item", "pv:" + "a" * 16 + ":" + "b" * 16, "--did", "照做"]) == 2


def test_orphan_personal_action_fails_verify(vc, cal):
    vc.append({"kind": "user_action", "item_id": "pv:" + "a" * 16 + ":" + "b" * 16, "decision_date": D, "did": "照做", "act_deadline": iso(close_of("2026-11-09"))})
    assert any("没有的决策" in e for e in vc.verify(cal)["errors"])


def test_main_chain_items_still_work(tmp_path, cal):
    """普通决策照旧写主链，不进 views。"""
    c = Chain(tmp_path / "led", lambda: datetime(2026, 11, 6, 20, tzinfo=CST))
    it = make_item(D, "veto", "000001.SZ", "veto_st", "sell", "none")
    c.append({"kind": "freeze", "key": f"freeze:{D}:veto", "decision_date": D, "section": "veto", "status": "ok", "next_session": cal.next_session(D),
              "result_visible_at": iso(cal.result_visible_at(D)), "computed_at_freeze": False, "shown_to_user": False, "items": [it]})
    assert cli(["act", "--item", it["item_id"], "--did", "照做"]) == 0
    assert [r["kind"] for r in c.read()] == ["freeze", "user_action"]
    assert not (tmp_path / "led" / "views" / "chain.jsonl").exists()


# ---------------------------------------------------------------------------- 命令行
def test_view_check_found_and_not_found(api, tmp_path, capsys):
    j = api.get(DG, params={"account": "a"}).json()
    f = tmp_path / "page.json"
    f.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
    assert cli(["view-check", "--file", str(f)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["digest"] == j["view"]["digest"] and out["matches"][0]["page"] == "diagnosis"
    j["holdings"][0]["reason"] = "改过"
    f.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
    assert cli(["view-check", "--file", str(f)]) == 1


def test_views_summary_before_and_after_visible(vc, cal, capsys):
    clk = [cal.result_visible_at(D) - timedelta(seconds=1)]
    c = Chain(vc.root, lambda: clk[0])
    c.append({"kind": "view", "key": "a", "page": "diagnosis", "decision_date": D, "digest": "a" * 64})
    clk[0] = cal.result_visible_at(D)
    c.append({"kind": "view", "key": "b", "page": "premarket", "decision_date": D, "digest": "b" * 64})
    c.append({"kind": "user_action", "item_id": "pv:" + "a" * 16 + ":" + "b" * 16, "decision_date": D, "did": "照做", "act_deadline": iso(close_of("2026-11-09"))})
    s = vw.summary(c.read(), cal)
    assert s["n_views"] == 2 and s["before_result_visible"] == 1 and s["after_result_visible"] == 1
    assert s["by_page"] == {"diagnosis": 1, "premarket": 1} and s["personal_actions"] == {"照做": 1} and "不能打分" in s["note"]


def test_views_summary_says_not_deployed(cal):
    assert "没部署" in vw.summary([], cal)["deployed_note"]


def test_verify_covers_views_chain(api, vc, capsys):
    api.get(DG, params={"account": "a"})
    assert cli(["verify"]) == 0
    os.chmod(vc.path, 0o644)
    vc.path.write_text(vc.path.read_text(encoding="utf-8").replace('"diagnosis"', '"premarket"'), encoding="utf-8")
    assert cli(["verify"]) == 4


def test_status_counts_views(api, tmp_path, cal, capsys):
    from quantmind.v2.decision_ledger.__main__ import write_status
    api.get(DG, params={"account": "a"})
    root = tmp_path / "led"
    assert write_status(root, Chain(root), cal, D, None)["views"]["n"] == 1


def test_report_has_views_block(api, tmp_path, capsys):
    api.get(DG, params={"account": "a"})
    assert cli(["report"]) == 0
    p = Path(capsys.readouterr().out.strip().splitlines()[-1])
    r = json.loads(p.read_text(encoding="utf-8"))
    assert r["views"]["n_views"] == 1 and r["primary"]["1"]["P2_followed_diff"]["counts"]["未记录"] == 0


# ---------------------------------------------------------------------------- 健康检查
def _health(tmp_path, n):
    s = (REPO / "scripts/v2/v2_health.sh").read_text(encoding="utf-8")
    snip = s[s.index("# --- decision_ledger begin"):s.index("# --- decision_ledger end")]
    d = tmp_path / "v2"
    (d / "decision_ledger").mkdir(parents=True)
    now = datetime.now(CST)
    (d / "decision_ledger/status.json").write_text(json.dumps({
        "run_at": iso(now), "decision_date": D, "next_session": str((now + timedelta(days=2)).date()), "result_visible_at": "2026-11-09T09:25:00+08:00", "n_ok": 4, "n_sections": 5,
        "any_backfilled": False, "sections": {}, "chain": {"n": 9, "verify_ok": True}, "views": {"n": n}}, ensure_ascii=False), encoding="utf-8")
    return subprocess.run(["bash", "-c", snip], env={**os.environ, "D": str(d)}, capture_output=True, text=True).stdout


def test_health_says_not_deployed_when_zero(tmp_path):
    assert "页面旁路事件 0 条（没部署" in _health(tmp_path, 0)


def test_health_counts_when_present(tmp_path):
    o = _health(tmp_path, 3)
    assert "页面旁路事件 3 条" in o and "没部署" not in o
