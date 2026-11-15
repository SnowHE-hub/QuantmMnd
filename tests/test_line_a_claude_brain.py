"""DeepSeek 不通时用 Haiku 跑大脑。不联网、不调用模型，账本、数据根都在临时目录。

重点是隐私边界：T-057 纸面账户的字段只在大脑路径放开；个人持仓库和真实账户规模任何路径都不外发。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from test_line_a_claude_research import AS_OF, MODEL, MSGS, TODAY, _budget, _cfg, _gate, _llm, _reply, _tree

from quantmind.line_a import brain, claude_brain as cb
from quantmind.line_a import claude_research as cr
from quantmind.line_a.harness import claude_llm as cl
from quantmind.line_a.harness.llm import BudgetExceededError, PrivateContentError
from quantmind.line_a.harness.loop import RunRecord

ISO = "2026-11-05"
REAL_AUM = "SENTINEL_REAL_AUM_8765432"
PERSONAL_TICKER = "999999.SH"
PAPER_CFG = {"tiers": {"aum_1e5": {"aum": 100000}, "aum_1e6": {"aum": 1000000}, "aum_1e7": {"aum": 10000000}}}
REPO = Path(__file__).resolve().parents[1]


def _tier(aum: int) -> dict:
    return {"aum": aum, "top_n": 10, "boards": ["MAIN"], "equity": aum * 1.01, "cash": aum * 0.1, "return_since_start": 0.01, "pool_ew_since_start": 0.0,
            "holdings": [{"ticker": "600000.SH", "name": "甲", "board": "MAIN", "shares": 100, "price": 10.0, "value": 1000.0, "weight": 0.1}],
            "orders_next_open": [{"side": "buy", "ticker": "600001.SH", "name": "乙", "board": "MAIN", "est_shares": 100, "ref_close": 9.0, "est_value": 900.0, "rank_in_target": 2}],
            "costs": {"secret": REAL_AUM}, "targets_latest": [PERSONAL_TICKER]}


def _rep() -> dict:
    return {"as_of": ISO, "mode": "formal", "today_is_rebalance": False, "next_rebalance": "2026-11-20", "personal_holdings": [PERSONAL_TICKER], "real_account": REAL_AUM,
            "tiers": {k: _tier(v["aum"]) for k, v in PAPER_CFG["tiers"].items()}}


def _root(tmp: Path, rep: dict | None = None) -> Path:
    r = tmp / "data/line_a_v2"
    (r / "runs" / ISO).mkdir(parents=True)
    (r / "runs" / ISO / "day_x.json").write_text(json.dumps({"outputs": {}}))
    (r / "formal" / ISO).mkdir(parents=True)
    (r / "formal" / ISO / "report.json").write_text(json.dumps(rep or _rep(), ensure_ascii=False))
    (r / "research/daily/2026-10-30").mkdir(parents=True)
    (r / "research/daily/2026-10-30/brain_memo.json").write_text("{}")
    return r


def _marker(tmp: Path, **kw) -> Path:
    p = tmp / "m.json"
    p.write_text(json.dumps({"model": MODEL, "effort": "high", "cache": True, "max_cases": 5, "daily_cap_usd": 0.5, "expires": "2026-11-30", "brain": True} | kw))
    return p


class Fake:
    """第 1 步调 market_state、formal_plan，第 2 步给一个标记。"""

    def __init__(self):
        self.bodies: list[dict] = []

    def __call__(self, url, headers, body):
        self.bodies.append(body)
        if len(self.bodies) == 1:
            blocks = [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "tool_use", "id": "a", "name": "market_state", "input": {}},
                      {"type": "tool_use", "id": "b", "name": "formal_plan", "input": {}}]
            return _reply(blocks=blocks, stop="tool_use", i=10, o=100)
        out = {"as_of": ISO, "summary": "总结", "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "留意", "evidence_ids": [f"formal:{ISO}"]}],
               "research_requests": [{"ticker": "600000.SH", "roles": ["A2"], "reason": "看公告"}]}
        return _reply(json.dumps(out, ensure_ascii=False), i=10, o=100)


def _run(tmp: Path, fake=None, cfg=None, marker=None, today: str = TODAY, paper_cfg=PAPER_CFG, logs=None) -> dict:
    return cb.run(tmp, ISO, marker=marker or _marker(tmp), cfg=cfg or _cfg(tmp / "b"), paper_cfg=paper_cfg, transport=fake or Fake(), key_fn=lambda: pytest.fail("替身不读密钥"),
                  today=lambda: today, log=(logs if logs is not None else []).append)


def _claude(tmp: Path) -> Path:
    return tmp / "data/line_a_v2_claude"


# ---------------------------------------------------------------------------- 纸面账户放开，其余不外发
def test_paper_plan_is_sent_but_nothing_outside_the_whitelist(tmp_path):
    _root(tmp_path)
    f = Fake()
    st = _run(tmp_path, f)
    assert st["state"] == "ok" and st["n_flags"] == 1 and len(f.bodies) == 2
    text = cl.canonical(f.bodies[1]).replace('\\"', '"')
    assert '"equity":' in text and '"cash":' in text and "aum_1e5" in text and "600000.SH" in text    # 纸面账户确实放开了
    for bad in (REAL_AUM, PERSONAL_TICKER, "personal_holdings", "real_account", "targets_latest", '"costs"'):
        assert bad not in text, bad


@pytest.mark.parametrize("field", cl.PAPER_FIELDS)
def test_paper_fields_open_only_on_the_brain_path(tmp_path, field):
    body = [*MSGS, {"role": "tool", "tool_call_id": "t", "content": "数据：" + field + " 1"}]
    with pytest.raises(PrivateContentError):                     # 研究路径照旧拦
        _llm(_budget(tmp_path), _gate(), lambda *a: pytest.fail("不该发送")).chat(body)
    _llm(_budget(tmp_path), _gate(), lambda u, h, b: _reply(), allow_paper=True).chat(body)


def test_research_llm_does_not_open_paper_fields():
    """claude_research 构造 ClaudeLLM 时不传 allow_paper，默认关闭。"""
    assert "allow_paper" not in (REPO / "quantmind/line_a/claude_research.py").read_text(encoding="utf-8")
    assert cl.ClaudeLLM.__dataclass_fields__["allow_paper"].default is False


@pytest.mark.parametrize("bad", ["/home/x/.local/share/quantmind/personal/h.db", "holdings_latest", "holdings_db", "personal_holdings", "real_aum", "账户规模 300 万", "我的持仓", "真实持仓",
                                 "我的账户", "本人账户", "account_size", "my holdings", "[PRIVATE]"])
def test_personal_markers_stay_blocked_on_the_brain_path(tmp_path, bad):
    sends = []
    llm = _llm(_budget(tmp_path), _gate(), lambda *a: sends.append(1), allow_paper=True)
    with pytest.raises(PrivateContentError):
        llm.chat([*MSGS, {"role": "tool", "tool_call_id": "t", "content": "数据：" + bad}])
    with pytest.raises(PrivateContentError):                     # 工具定义里也查
        llm.chat(MSGS, tools=[{"type": "function", "function": {"name": "x", "description": bad}}])
    assert sends == []


def test_paper_and_personal_lists_do_not_overlap():
    assert not set(cl.PAPER_FIELDS) & set(cl.PERSONAL_MARKERS)
    assert set(cl.PRIVATE_MARKERS) == set(cl.PAPER_FIELDS) | set(cl.PERSONAL_MARKERS)


@pytest.mark.parametrize("change", ["extra_tier", "missing_tier", "aum"])
def test_plan_that_is_not_the_paper_config_is_refused(tmp_path, change):
    rep = _rep()
    if change == "extra_tier":
        rep["tiers"]["real"] = _tier(1234567)
    elif change == "missing_tier":
        del rep["tiers"]["aum_1e7"]
    else:
        rep["tiers"]["aum_1e6"]["aum"] = 1234567
    _root(tmp_path, rep)
    f = Fake()
    with pytest.raises(cr.Refused, match="formal.yaml"):
        _run(tmp_path, f)
    assert f.bodies == []


@pytest.mark.parametrize("change", ["extra_tier", "other_tier", "aum"])
def test_changing_the_yaml_does_not_open_more_tiers(tmp_path, change):
    """计划和 yaml 一起改也不行：用户同意的是写死的三档。"""
    rep, cfg = _rep(), json.loads(json.dumps(PAPER_CFG))
    if change == "extra_tier":
        rep["tiers"]["aum_real"], cfg["tiers"]["aum_real"] = _tier(1234567), {"aum": 1234567}
    elif change == "other_tier":
        rep["tiers"]["aum_real"] = rep["tiers"].pop("aum_1e7")
        cfg["tiers"]["aum_real"] = cfg["tiers"].pop("aum_1e7")
    else:
        rep["tiers"]["aum_1e6"]["aum"] = cfg["tiers"]["aum_1e6"]["aum"] = 1234567
    _root(tmp_path, rep)
    f = Fake()
    with pytest.raises(cr.Refused, match="T-057"):
        _run(tmp_path, f, paper_cfg=cfg)
    assert f.bodies == []


def test_paper_tiers_constant_is_the_three_t057_books():
    assert cb.PAPER_TIERS == {"aum_1e5": 100000, "aum_1e6": 1000000, "aum_1e7": 10000000}


def test_real_paper_config_passes():
    from quantmind.line_a.formal import load_cfg
    c = load_cfg()
    rep = {"tiers": {k: {"aum": v["aum"]} for k, v in c["tiers"].items()}}
    cb.assert_paper_formal(rep, c)
    assert set(c["tiers"]) == {"aum_1e5", "aum_1e6", "aum_1e7"}


def test_personal_store_is_never_opened(tmp_path):
    """运行时审计：跑一次大脑，没有 open 或 sqlite 连接碰到个人持仓库。"""
    _root(tmp_path)
    seen: list[str] = []
    active = [True]

    def hook(event, args):
        if active[0] and event in ("open", "sqlite3.connect") and args and ".local/share/quantmind" in str(args[0]):
            seen.append(str(args[0]))
    sys.addaudithook(hook)
    try:
        assert _run(tmp_path)["state"] == "ok"
    finally:
        active[0] = False
    assert seen == []


@pytest.mark.parametrize("name", ["brain.py", "claude_brain.py", "formal.py"])
def test_brain_code_has_no_route_to_the_personal_store(name):
    src = (REPO / "quantmind/line_a" / name).read_text(encoding="utf-8")
    assert ".local/share" not in src and "holdings_db" not in src


# ---------------------------------------------------------------------------- 输出和账本
def test_output_goes_to_claude_root_only_and_is_labelled(tmp_path):
    root = _root(tmp_path)
    before = _tree(root)
    st = _run(tmp_path)
    assert _tree(root) == before and not (root / "brain").exists()
    day = _claude(tmp_path) / "research/daily" / ISO
    assert json.loads((day / "brain_memo.json").read_text(encoding="utf-8"))["flags"][0]["ticker"] == "600000.SH"
    run = json.loads((day / "brain_run.json").read_text(encoding="utf-8"))
    assert run["model"] == MODEL and run["series"] == cb.SERIES
    status = json.loads((day / "brain_status.json").read_text(encoding="utf-8"))
    assert status == st and st["model"] == MODEL and st["bucket"] == cl.BUCKET and st["series"] == "T-056-H"
    row = json.loads((_claude(tmp_path) / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert row["model"] == MODEL and row["series"] == "T-056-H" and row["as_of"] == ISO and row["action"] == "caution"


def test_ledger_marks_model_and_counts_toward_the_daily_cap(tmp_path):
    _root(tmp_path)
    st = _run(tmp_path)
    rows = cl._entries(tmp_path / "b/ledger")[0]
    assert len(rows) == 2 and all(r["model"] == MODEL and r["meta"]["role"] == "A0" and r["tag"] == cl.TAG for r in rows)
    assert (tmp_path / "b/ledger" / f"prod_research_{MODEL}.jsonl").exists()
    assert st["usage_a0"]["calls"] == 2 and st["day_spent_usd"] == pytest.approx(st["usage_a0"]["cost_usd"])


def _spent(tmp: Path, usd: float) -> dict:
    cfg = _cfg(tmp / "b")
    b = cl.ClaudeBudget(cfg, today=lambda: TODAY)
    b.append(b.ledger_path(MODEL), {"utc": f"{TODAY}T01:00:00+00:00", "provider": "claude", "status": 200, "cost_usd": usd, "tag": cl.TAG, "as_of": AS_OF})
    return cfg


def test_admission_minimum_is_the_research_reserve():
    assert cb.BRAIN_MIN_USD is cr.BRAIN_RESERVE_USD and cb.BRAIN_MIN_USD == 0.04


@pytest.mark.parametrize("spent,runs", [(0.4599, True), (0.4601, False), (0.465, False), (0.4699, False), (0.495, False)])
def test_admission_needs_the_minimum_left(tmp_path, spent, runs):
    """0.50 − 已花 < 0.04：0 次发送，没有产出。剩 0.03–0.04 时以前会放行，花了钱却跑不完。"""
    _root(tmp_path)
    cfg = _spent(tmp_path, spent)
    f = Fake()
    if runs:
        assert _run(tmp_path, f, cfg=cfg)["state"] == "ok" and f.bodies
    else:
        with pytest.raises(cr.Refused, match="不开跑"):
            _run(tmp_path, f, cfg=cfg)
        assert f.bodies == [] and not _claude(tmp_path).exists()


def test_admission_refusal_exits_3(tmp_path, monkeypatch, capsys):
    _root(tmp_path)
    cfg = _spent(tmp_path, 0.48)
    monkeypatch.setattr(cr, "load_budget_cfg", lambda p=None: cfg)
    monkeypatch.setattr(cb, "ClaudeBudget", lambda c, today=None: cl.ClaudeBudget(c, today=lambda: TODAY))
    assert cb.main(["--as-of", ISO, "--data-root", str(tmp_path), "--marker", str(_marker(tmp_path))]) == 3
    assert "不开跑" in capsys.readouterr().out


def test_cap_hit_mid_run_writes_status_and_no_flags(tmp_path):
    """开跑时够，途中到线：写 state=budget 的状态再抛，看得到花掉的钱。"""
    _root(tmp_path)
    cfg = _spent(tmp_path, 0.459)
    sends = []

    def t(u, h, body):
        sends.append(1)
        return _reply(blocks=[{"type": "tool_use", "id": f"a{len(sends)}", "name": "bypass_events", "input": {"importance": "major" if len(sends) % 2 else "watch"}}],
                      stop="tool_use", i=10, o=body["max_tokens"])
    with pytest.raises(BudgetExceededError, match="日上限"):
        _run(tmp_path, t, cfg=cfg)
    st = json.loads((_claude(tmp_path) / "research/daily" / ISO / "brain_status.json").read_text(encoding="utf-8"))
    assert st["state"] == "budget" and "日上限" in st["cap_stop"] and st["breach"] is None
    assert st["usage_a0"]["calls"] == len(sends) >= 1 and st["usage_a0"]["cost_usd"] > 0 and st["day_spent_usd"] <= 0.5
    assert st["model"] == MODEL and st["series"] == cb.SERIES
    assert not (_claude(tmp_path) / "brain/flags_ledger.jsonl").exists()


def test_research_leaves_a_reserve_for_the_brain(tmp_path, monkeypatch):
    from test_line_a_claude_research import _f4, _fake_runner, _lake, _worst_list
    _lake(tmp_path)
    made: list = []
    real = cr.RunGate

    def spy(*a, **k):
        made.append(real(*a, **k))
        return made[-1]
    monkeypatch.setattr(cr, "RunGate", spy)
    bypass, hold = _worst_list()

    def go(marker):
        return cr.run(tmp_path, ISO, marker=marker, cfg=_cfg(tmp_path / "b"), inputs=(_f4(), bypass, hold, {}), transport=lambda u, h, b: _reply(), case_runner=_fake_runner([]),
                      today=lambda: TODAY, log=lambda m: None)
    st = go(_marker(tmp_path, brain=True))
    assert made[0].cap_usd == pytest.approx(0.445) and made[1].cap_usd == pytest.approx(0.46)
    assert st["daily_cap_usd"] == 0.5 and st["brain_reserve_usd"] == 0.04
    made.clear()
    st = go(_marker(tmp_path, brain=False))
    assert made[0].cap_usd == pytest.approx(0.485) and made[1].cap_usd == pytest.approx(0.5) and st["brain_reserve_usd"] == 0.0


def test_ledger_readable_by_qmv2_budget(tmp_path):
    p = Path("/home/lenovo/projects/qmv2-integration/quantmind/line_a/harness/llm.py")
    if not p.exists():
        pytest.skip("没有 qmv2-integration 工作树")
    spec = importlib.util.spec_from_file_location("u23b_qmv2_llm", p)
    m = importlib.util.module_from_spec(spec)
    sys.modules["u23b_qmv2_llm"] = m
    spec.loader.exec_module(m)
    _root(tmp_path)
    cfg = _cfg(tmp_path / "b")
    st = _run(tmp_path, cfg=cfg)
    assert m.ProviderBudget(cfg, bucket=cl.BUCKET, today=lambda: TODAY).claude_spent() == pytest.approx(st["day_spent_usd"])


def test_rerun_does_not_duplicate_flags(tmp_path):
    _root(tmp_path)
    f = Fake()
    cfg = _cfg(tmp_path / "b")
    _run(tmp_path, f, cfg=cfg)
    n = len(f.bodies)
    assert _run(tmp_path, f, cfg=cfg)["state"] == "already_done" and len(f.bodies) == n
    assert len((_claude(tmp_path) / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines()) == 1


# ---------------------------------------------------------------------------- 开关
def test_marker_without_brain_field_does_nothing(tmp_path):
    root = _root(tmp_path)
    before = _tree(root)
    m = _marker(tmp_path)
    d = json.loads(m.read_text())
    del d["brain"]
    m.write_text(json.dumps(d))
    f = Fake()
    assert _run(tmp_path, f, marker=m) == {"state": "off"}
    assert f.bodies == [] and _tree(root) == before and not _claude(tmp_path).exists()


@pytest.mark.parametrize("v", ["true", 1, None])
def test_marker_brain_must_be_a_bool(tmp_path, v):
    _root(tmp_path)
    with pytest.raises(cr.Refused, match="brain"):
        _run(tmp_path, marker=_marker(tmp_path, brain=v))


def test_expired_and_missing_inputs_refuse(tmp_path):
    root = _root(tmp_path)
    f = Fake()
    with pytest.raises(cr.Refused, match="到期"):
        _run(tmp_path, f, today="2026-12-01")
    with pytest.raises(cr.Refused, match="不存在"):
        _run(tmp_path, f, marker=tmp_path / "none.json")
    cfg = _cfg(tmp_path / "b")
    cfg[cl.BUCKET]["window"]["end"] = "2026-11-04"
    with pytest.raises(BudgetExceededError, match="窗口"):
        _run(tmp_path, f, cfg=cfg)
    (root / "formal" / ISO / "report.json").unlink()
    with pytest.raises(cr.Refused, match="正式计划"):
        _run(tmp_path, f)
    assert f.bodies == []


def test_main_refusal_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cr, "load_budget_cfg", lambda p=None: _cfg(tmp_path / "b"))
    assert cb.main(["--as-of", ISO, "--data-root", str(tmp_path), "--marker", str(tmp_path / "none.json")]) == 3
    assert "拒绝运行" in capsys.readouterr().out


def test_stop_mid_run_writes_no_flags(tmp_path):
    """第 1 步之后比值击穿：运行停止，不写半截的标记。"""
    _root(tmp_path)

    def t(u, h, body):
        return _reply(blocks=[{"type": "tool_use", "id": "a", "name": "market_state", "input": {}}], stop="tool_use", i=1_000_000, o=10)
    with pytest.raises(BudgetExceededError):
        _run(tmp_path, t)
    assert not (_claude(tmp_path) / "brain/flags_ledger.jsonl").exists()
    st = json.loads((_claude(tmp_path) / "research/daily" / ISO / "brain_status.json").read_text(encoding="utf-8"))
    assert st["state"] == "budget" and "比值" in st["breach"] and st["usage_a0"]["calls"] == 1
    assert st["cap_stop"] == ("本次运行已停止：" + st["breach"][:200])[:200]    # 记的是异常原文，不是闸门里的原因


# ---------------------------------------------------------------------------- DeepSeek 路径不变、下游
def test_deepseek_brain_writes_exactly_as_before(tmp_path, monkeypatch):
    out = _root(tmp_path)
    used = {}

    def fake_run_role(llm, role, task, meta=None):
        used["llm"] = llm
        used["research"] = bt_holder["bt"].research
        return RunRecord("A0", "ok", {"as_of": ISO, "summary": "s", "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "r", "evidence_ids": ["e"]}], "research_requests": []},
                         evidence={"e": {"evidence_id": "e"}})
    bt_holder: dict = {}
    real = brain.BrainTools

    def spy(*a, **k):
        bt_holder["bt"] = real(*a, **k)
        return bt_holder["bt"]
    monkeypatch.setattr(brain, "BrainTools", spy)
    monkeypatch.setattr(brain, "run_role", fake_run_role)
    res = brain.run(tmp_path, out, ISO, _rep())
    assert res["status"] == "ok" and type(used["llm"]).__name__ == "LLM" and used["llm"].ledger == out / "research/daily" / ISO / "ledger/_brain.jsonl"
    assert used["research"] == out / "research/daily" / ISO
    assert json.loads((out / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines()[0]).keys() == {"as_of", "ticker", "action", "reason", "evidence_ids", "prompt_rev", "would_drop_pre_rev"}     # T-056 事后改动 1 及其补充
    assert "model" not in json.loads((out / "research/daily" / ISO / "brain_run.json").read_text(encoding="utf-8"))


def test_brain_reads_research_from_claude_root_and_day_outputs_from_input_root(tmp_path):
    root = _root(tmp_path)
    claude = _claude(tmp_path)
    d = claude / "research/daily" / ISO
    d.mkdir(parents=True)
    (d / "f9_summaries.json").write_text(json.dumps([{"ticker": "600000.SH", "first_pass": [{"text": "Claude 要点"}]}]))
    bt = brain.BrainTools(tmp_path, root, ISO, _rep(), research_root=claude)
    assert bt.research_summary("600000.SH")["points"] == ["Claude 要点"]
    assert bt.market_state()["evidence_id"] == f"market:{ISO}"


def test_deepseek_consumers_do_not_see_claude_brain(tmp_path):
    from quantmind.line_a import formal
    root = _root(tmp_path)
    _run(tmp_path)
    assert brain.latest_requests(root, "2026-11-06") == []
    assert formal._research_for(root, ISO, {"600000.SH"}) == ({}, {})
    assert brain.latest_requests(_claude(tmp_path), "2026-11-06") == ["600000.SH"]


def test_brain_requests_do_not_change_the_claude_case_list(tmp_path):
    """Claude 根里的研究请求不进 5 案名单：选案规则不变。"""
    from test_line_a_claude_research import NO_HIST, _f4, _lake
    import pandas as pd
    from quantmind.line_a import f6_research as f6
    days = f6.open_days(_lake(tmp_path))
    got = cr.make_selector(5, {}, log=lambda m: None)(ISO, _f4(), pd.DataFrame(columns=["ticker", "importance", "n_events"]), set(), NO_HIST, days, cr.case_cfg(5), brain_requests=["600999.SH"])
    assert "600999.SH" not in set(got["ticker"])


def test_gate_treats_brain_step_as_tail():
    spec = importlib.util.spec_from_file_location("u23b_rel_gate", REPO / "scripts/line_a/rel_gate.py")
    g = importlib.util.module_from_spec(spec)
    sys.modules["u23b_rel_gate"] = g
    spec.loader.exec_module(g)
    assert g.STEP_TIERS["brain_claude"][0] == "tail"
    base = ["books exit 0 t", "ALL DONE t", "research exit 0 t (soft)", "formal exit 0 t (soft)", "ledger exit 0 t (soft)"]
    ok = g.evaluate("\n".join([*base, "brain_claude start t", "brain_claude exit 0 t (soft)"]) + "\n", None, data_steps=())
    bad = g.evaluate("\n".join([*base, "brain_claude start t", "brain_claude exit 3 t (soft)"]) + "\n", None, data_steps=())
    assert ok["kind"] == "full"
    assert bad["kind"] == "partial" and bad["hold_v2"] is False and "tail=brain_claude:rc=3" in bad["detail"]


def test_deadlines_fit_inside_the_shell_timeout():
    t = (REPO / "scripts/line_a/daily_shadow.sh").read_text(encoding="utf-8")
    assert "soft_step brain_claude timeout -k 60 1200" in t
    assert cb.DEADLINE_S < cb.READ_UNTIL_S < 1200
