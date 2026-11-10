"""三棵树的内容：judge/（裁判层）、research/（研究层）、ops/（站长运维，含结构化健康摘要）.

规矩：
- 每个文件都是通用外层结构；缺产物标 missing，不标 ok，不拿更早的数据顶替；
- 字段走白名单，纸面资金档用化名，金额、股数、资金规模一概不取；
- judge/、research/ 的原因文字不带任务名、路径、预算；这些只进 ops/；
- research/ 的卡片只从主链的冻结事件渲染（增补 W9 第 3 条），版本用冻结事件哈希的前 16 位指认。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger.freeze import tier_alias
from quantmind.v2.decision_ledger.privacy import scrub
from quantmind.v2.decision_ledger.timing import Calendar, close_of, iso, parse_ts
from quantmind.v2.mobile_export import sources as src
from quantmind.v2.mobile_export.core import envelope, gate, with_staleness

REPO = Path(__file__).resolve().parents[3]
CAL_BACK = 60                       # 随快照下发的日历往回带多少个交易日
PAPER_FIELDS = ("account_ret", "control_ret", "account_minus_control", "account_max_dd", "control_max_dd", "avg_exposure",
                "pool_ew_ret", "full_hs300_ret", "n_days", "start", "end", "first_trade")
CARD_SECTIONS = {"premarket": "candidates.json", "paper_orders": "paper_orders.json", "brain": "brain.json"}
MERGED_CARD = frozenset({"paper_orders"})          # 增补 W13.2：只有这一段用合并卡
EXEMPT = frozenset({"brain", "regime_v4"})         # 不把整体结论拖下来的环节：大脑标记单列原因，影子态势没有进线上决策
SRC_FREEZE = "账本冻结事件"


@dataclass
class Ctx:
    paths: src.Paths
    cal: Calendar
    now: datetime
    d: str                       # 数据日（也是决策日）
    e: str                       # 应到的数据日 = 现在已经收盘的最近一个交易日
    events: list | None          # cron.log
    chain: dict = field(default_factory=dict)
    regime: dict | None = None
    regime_error: str | None = None

    @property
    def gen(self) -> str:
        return iso(self.now)

    @property
    def visible(self) -> datetime:
        return self.cal.result_visible_at(self.d)

    def env(self, status: str, source: str, *, present: bool = True, as_of: str | None = None, **kw) -> dict:
        a = as_of or (self.d if present and status not in ("missing",) else None)
        return with_staleness(envelope(status, as_of=a, expected_as_of=self.e, generated_at=self.gen, source=source, **kw))


def make_ctx(paths: src.Paths, cal: Calendar, now: datetime, data_date: str | None = None) -> Ctx:
    e = cal.latest_closed(now)
    events = src.cron_events(paths)
    d = data_date or src.last_done(events) or e
    if not cal.is_trading(d):
        raise ValueError(f"{d} 不是交易日")
    if d > e:
        raise ValueError(f"{d} 还没有收盘")
    ctx = Ctx(paths, cal, now, d, e, events, chain=src.read_chain(paths.ledger_dir))
    try:
        ctx.regime = src.regime_day(paths, d)
    except Exception as ex:  # noqa: BLE001  读坏了的文件不能挡住其余的导出；只记类型，不记内容
        ctx.regime_error = type(ex).__name__
    return ctx


# ---------------------------------------------------------------------------- 健康摘要（ops/health.json）
def _step(ctx: Ctx, sid: str, title: str, status: str, *, arrived_at: str | None = None, reason: str | None = None, detail: dict | None = None,
          last_available: str | None = None, labels=()) -> dict:
    present = status not in ("missing", "unknown")
    stale = present and ctx.d < ctx.e
    if status == "ok" and stale:
        status, reason = "stale", f"应为 {ctx.e}，现为 {ctx.d}"
    late = bool(arrived_at) and parse_ts(arrived_at) >= ctx.visible
    return {"id": sid, "title": title, "status": status, "reason": reason, "as_of": ctx.d if present else None, "expected_as_of": ctx.e,
            "arrived_at": arrived_at, "missing": status == "missing", "stale": stale, "arrived_after_result_visible": late,
            "last_available": last_available, "labels": list(labels), "detail": detail or {}}


def production_state(ctx: Ctx, d: str) -> dict:
    """cron.log 里某一天的夜间生产：done / FAILED / 只见开始 / 查不到。"""
    if ctx.events is None:
        return {"status": "unknown", "reason": "读不到夜间生产的运行日志", "arrived_at": None, "detail": {}}
    evs = [x for x in ctx.events if x["date"] == d]
    starts = [x["at"] for x in evs if x["kind"] == "start"]
    done = [x["at"] for x in evs if x["kind"] == "done"]
    failed = [x["at"] for x in evs if x["kind"] == "failed"]
    held = [x["at"] for x in evs if x["kind"] == "held"]
    grade = [x["raw"] for x in evs if x["kind"] == "stale"]
    detail = {"attempts": len(starts), "failed_attempts": len(failed), "started_at": starts[0] if starts else None,
              "retried_after_failure": bool(done and failed), "grade_raw": grade[-1] if grade else None}
    if done:
        why = [x for x in ("失败后重试成功" if failed else None, f"完成后的判定（原话：STALE {grade[-1]}）" if grade else None) if x]
        return {"status": "ok", "reason": "；".join(why) or None, "arrived_at": max(done), "detail": detail}
    if held:
        return {"status": "unknown", "reason": "主线完成，后续环节在等待（原话：HELD）", "arrived_at": None, "detail": detail | {"held_at": max(held)}}
    if failed:
        return {"status": "failed", "reason": "夜间生产失败（原话：FAILED），之后没有见到完成标记", "arrived_at": None,
                "detail": detail | {"failed_at": max(failed)}}
    if starts:
        return {"status": "unknown", "reason": "夜间生产已开始，没有见到完成或失败标记（可能还在运行）", "arrived_at": None, "detail": detail}
    return {"status": "missing", "reason": "运行日志里没有这一天的夜间生产", "arrived_at": None, "detail": detail}


def _research_root(ctx: Ctx, name: str) -> Path | None:
    for r in ctx.paths.research_roots:
        p = r / "research/daily" / ctx.d / name
        if p.is_file():
            return p
    return None


def _quota(st: dict | None) -> dict | None:
    """外部模型额度：只取已用、上限、到期日和是否触顶，不取调用明细和账本路径。"""
    if not st:
        return None
    return {"day_spent_usd": st.get("day_spent_usd"), "daily_cap_usd": st.get("daily_cap_usd"), "temporary_until": st.get("temporary_until"),
            "cap_stopped": bool(st.get("cap_stop")), "breach": bool(st.get("breach"))}


def ledger_step(ctx: Ctx, st: dict | None) -> dict:
    if st is None:
        return _step(ctx, "ledger_freeze", "账本冻结", "missing", reason="读不到账本的 status.json")
    secs = st.get("sections") or {}
    detail = {"decision_date": st.get("decision_date"), "n_ok": st.get("n_ok"), "n_sections": st.get("n_sections"), "drift": st.get("drift") or [],
              "any_backfilled": st.get("any_backfilled"), "verify_ok": (st.get("chain") or {}).get("verify_ok"), "run_at": st.get("run_at"),
              "sections": {k: {a: v.get(a) for a in ("status", "at", "backfilled", "reconstructed", "n_items", "reason")} for k, v in secs.items()}}
    if st.get("decision_date") != ctx.d:
        return _step(ctx, "ledger_freeze", "账本冻结", "missing", reason=f"账本还没有冻结 {ctx.d}（冻结在夜间生产之后单独运行）",
                     last_available=st.get("decision_date"), detail=detail)
    at = max((v["at"] for v in secs.values() if v.get("at")), default=None)
    if detail["verify_ok"] is False:
        return _step(ctx, "ledger_freeze", "账本冻结", "failed", arrived_at=at, reason="账本自己的链校验没有通过", detail=detail)
    bad = sorted(k for k, v in secs.items() if v.get("status") != "ok")
    if not st.get("all_ok"):
        why = "；".join(f"{k}：{secs[k].get('reason') or '未冻结'}" for k in bad) or "有段没有冻结"
        return _step(ctx, "ledger_freeze", "账本冻结", "missing", arrived_at=at, reason=f"{st.get('n_ok')}/{st.get('n_sections')} 段冻结。{why}", detail=detail)
    return _step(ctx, "ledger_freeze", "账本冻结", "ok", arrived_at=at, detail=detail)


def health(ctx: Ctx) -> dict:
    p, d = ctx.paths, ctx.d
    steps = []
    prod = production_state(ctx, d)
    day = src.day_steps(p, d)
    steps.append(_step(ctx, "production", "夜间生产", prod["status"], arrived_at=prod["arrived_at"], reason=prod["reason"],
                       detail=prod["detail"] | {"steps": day, "steps_note": None if day is not None else "读不到当日的分步状态文件"}))

    f = p.data_root / "formal" / d / "report.json"
    rep = src.read_json(f)
    if rep is None:
        steps.append(_step(ctx, "formal_report", "正式日报", "missing", reason="没有当日的正式日报，或文件读不了",
                           last_available=src.last_dated_dir(p.data_root / "formal", d)))
    elif rep.get("as_of") != d:
        steps.append(_step(ctx, "formal_report", "正式日报", "failed", arrived_at=src.mtime_iso(f), reason=f"日报自称的日期是 {rep.get('as_of')}，不是 {d}"))
    else:
        steps.append(_step(ctx, "formal_report", "正式日报", "ok", arrived_at=src.mtime_iso(f),
                           detail={"mode": rep.get("mode"), "today_is_rebalance": rep.get("today_is_rebalance"), "next_rebalance": rep.get("next_rebalance"),
                                   "kill_switch": rep.get("kill_switch")}))

    rs = _research_root(ctx, "status.json")
    st = src.read_json(rs) if rs else None
    if st is None:
        steps.append(_step(ctx, "research", "个股研究", "missing", reason="没有当日的研究运行状态"))
    else:
        raw = st.get("state")
        steps.append(_step(ctx, "research", "个股研究", "ok", arrived_at=src.mtime_iso(rs), reason=None if raw == "ok" else f"没有全部完成（原话：{raw}）",
                           detail={"state_raw": raw, "n_selected": st.get("n_selected"), "n_ok": st.get("n_ok"),
                                   "by_status": [{"state": str(k), "n": v} for k, v in sorted((st.get("by_status") or {}).items())],
                                   "root": rs.parents[3].name, "llm_quota": _quota(st)}))

    memo = _research_root(ctx, "brain_memo.json")
    if memo is None:
        steps.append(_step(ctx, "brain", "大脑标记", "missing", reason="没有当日的大脑备忘（当天没有运行，或没有写出）"))
    else:
        bs = src.read_json(memo.with_name("brain_status.json"))
        steps.append(_step(ctx, "brain", "大脑标记", "ok", arrived_at=src.mtime_iso(memo),
                           detail={"state_raw": (bs or {}).get("state"), "n_flags": (bs or {}).get("n_flags"), "root": memo.parents[3].name,
                                   "llm_quota": _quota(bs)}))

    ms = sorted((p.data_root / "v2/daily" / d).glob("manifest_*.json"))
    man = src.read_json(ms[-1]) if ms else None
    if man is None:
        steps.append(_step(ctx, "daily_v2", "V2 增量", "missing", reason="没有当日的 V2 清单" if not ms else "当日的 V2 清单读不了",
                           last_available=src.last_dated_dir(p.data_root / "v2/daily", d)))
    else:
        rcs = {k: v.get("rc") for k, v in (man.get("steps") or {}).items() if isinstance(v, dict)}
        bad = sorted(k for k, v in rcs.items() if v != 0)
        ok = man.get("rc") == 0 and not bad
        steps.append(_step(ctx, "daily_v2", "V2 增量", "ok" if ok else "failed", arrived_at=src.mtime_iso(ms[-1]),
                           reason=None if ok else f"有步骤出错：{'、'.join(bad) or '总退出码不是 0'}", detail={"rc": man.get("rc"), "steps": rcs, "n_manifests": len(ms)}))

    if ctx.regime_error:
        steps.append(_step(ctx, "regime", "市场态势", "failed", reason=f"读取态势标签出错（{ctx.regime_error}）"))
    elif ctx.regime is None:
        steps.append(_step(ctx, "regime", "市场态势", "missing", reason="没有当日的态势标签"))
    else:
        steps.append(_step(ctx, "regime", "市场态势", "ok", arrived_at=ctx.regime["arrived_at"],
                           detail={"state": ctx.regime["state"], "rule_version": ctx.regime["rule_version"]}))

    v4 = sorted((p.data_root / "v2/regime").glob(f"*/regime_v4_{d}.manifest.json"))
    steps.append(_step(ctx, "regime_v4", "态势 v4（影子运行）", "ok", arrived_at=src.mtime_iso(v4[-1]), labels=["待验证"]) if v4 else
                 _step(ctx, "regime_v4", "态势 v4（影子运行）", "missing", reason="没有当日的影子态势清单", labels=["待验证"]))

    pc = p.data_root / "v2/paper_control" / d / "paper_control.json"
    steps.append(_step(ctx, "paper_control", "纸面对照", "ok", arrived_at=src.mtime_iso(pc)) if src.read_json(pc) is not None else
                 _step(ctx, "paper_control", "纸面对照", "missing", reason="没有当日的纸面对照，或文件读不了",
                       last_available=src.last_dated_dir(p.data_root / "v2/paper_control", d)))

    steps.append(ledger_step(ctx, src.read_json(p.ledger_dir / "status.json")))
    ch = ctx.chain
    steps.append(_step(ctx, "ledger_chain", "账本链", "ok", detail={"n": len(ch["rows"]), "partial_tail": ch["partial_tail"]}) if ch["hash_ok"] else
                 _step(ctx, "ledger_chain", "账本链", "failed" if ch["exists"] else "missing", reason="；".join(ch["errors"][:3]) or "链读不了"))

    core = [s for s in steps if s["id"] not in EXEMPT]
    not_ok = [s["id"] for s in core if s["status"] not in ("ok", "stale")]
    if prod["status"] == "failed":
        overall = "失败"
    elif prod["status"] in ("unknown", "missing"):
        overall = "未知"
    elif ctx.d < ctx.e:
        overall = "部分陈旧"
    else:
        overall = "仅核心" if not_ok else "完整"
    data = {"data_date": d, "expected_data_date": ctx.e, "stale_trading_days": len(ctx.cal.between(d, ctx.e)),
            "next_session": ctx.cal.next_session(d), "result_visible_at": iso(ctx.visible),
            "minutes_to_result_visible": None if not prod["arrived_at"] else round((ctx.visible - parse_ts(prod["arrived_at"])).total_seconds() / 60, 1),
            "overall": overall, "not_ok": not_ok, "exempt_not_ok": [s["id"] for s in steps if s["id"] in EXEMPT and s["status"] not in ("ok", "stale")],
            "counts": dict(Counter(s["status"] for s in steps)), "steps": steps,
            "expected_day": None if d == ctx.e else {"date": ctx.e} | {k: v for k, v in production_state(ctx, ctx.e).items() if k != "detail"}}
    notes = ["各环节的原话照录，不翻译成好或坏", "到达时刻取产物文件的修改时间或运行日志里的时刻", "这里只复核账本链的哈希，完整校验看账本自己的定时任务"]
    return ctx.env("ok", "夜间生产运行日志、当日产物、账本状态文件", data=data, notes=notes)


def ledger_doc(ctx: Ctx) -> dict:
    ch = ctx.chain
    if not ch["exists"]:
        return ctx.env("missing", "决策账本主链", reason="没有账本链文件")
    rows = ch["rows"]
    st = src.read_json(ctx.paths.ledger_dir / "status.json") or {}
    data = {"n": len(rows), "head": rows[-1]["hash"] if rows else None, "head_recorded_at": rows[-1]["recorded_at"] if rows else None,
            "by_kind": dict(Counter(r.get("kind") for r in rows)), "hash_ok": ch["hash_ok"], "errors": ch["errors"][:5], "partial_tail": ch["partial_tail"],
            "n_drift": sum(r.get("kind") == "drift" for r in rows), "n_user_action": sum(r.get("kind") == "user_action" for r in rows),
            "status_verify_ok": (st.get("chain") or {}).get("verify_ok"), "status_run_at": st.get("run_at"), "views_n": (st.get("views") or {}).get("n")}
    if not ch["hash_ok"]:
        return ctx.env("failed", "决策账本主链", reason="账本链的哈希复核没有通过：" + "；".join(ch["errors"][:3]))
    return ctx.env("ok", "决策账本主链（只读，复核了哈希）", data=data)


# ---------------------------------------------------------------------------- 裁判层（judge/）
def judge_status(ctx: Ctx) -> dict:
    prod = production_state(ctx, ctx.d)
    source = "夜间更新的完成标记和交易日历"
    if prod["status"] == "failed":
        return ctx.env("failed", source, reason="这一天的数据更新没有完成")
    if prod["status"] != "ok":
        return ctx.env("unknown", source, reason="查不到这一天数据更新的状态")
    nxt = ctx.cal.next_session(ctx.d)
    data = {"data_through": ctx.d, "expected_data_date": ctx.e, "updated": ctx.d == ctx.e, "updated_at": prod["arrived_at"],
            "decision_date": ctx.d, "next_session": nxt, "next_decision_date": nxt, "result_visible_at": iso(ctx.visible),
            "act_deadline": iso(close_of(nxt)), "arrived_after_result_visible": parse_ts(prod["arrived_at"]) >= ctx.visible}
    return ctx.env("ok", source, data=data)


def judge_calendar(ctx: Ctx) -> dict:
    days = ctx.cal.days
    i = max(0, ctx.cal.index(ctx.d) - CAL_BACK)
    return ctx.env("ok", "交易日历（含未来）", data={"days": days[i:], "through": days[-1]},
                   notes=["手机用它判断今天应有哪个数据日；日历到期前要更新"])


def _state_names() -> dict:
    try:
        import yaml
        cfg = yaml.safe_load((REPO / "configs/v2/regime.yaml").read_text(encoding="utf-8"))
        return {str(k): v.get("name") for k, v in (cfg.get("states") or {}).items()}
    except Exception:  # noqa: BLE001  名称只是显示用，读不到就只给代号
        return {}


def judge_regime(ctx: Ctx) -> dict:
    if ctx.regime_error:
        return ctx.env("failed", "态势标签", reason="读取态势标签时出错")
    r = ctx.regime
    if r is None:
        return ctx.env("missing", "态势标签", reason="没有这一天的市场态势")
    names = _state_names()
    data = {"state": r["state"], "state_name": names.get(r["state"]), "raw_state": r["raw_state"], "raw_state_name": names.get(r["raw_state"]),
            "warmup": r["warmup"], "days_in_state": r["days_in_state"], "rule_version": r["rule_version"]}
    return ctx.env("ok", "态势标签（按当日收盘后可得的数据）", data=data, notes=["预热期内的状态仅供参考"] if r["warmup"] else [])


def judge_paper(ctx: Ctx) -> dict:
    source = "纸面账户与沪深 300 加现金的对照"
    base = ctx.paths.data_root / "v2/paper_control"
    pc = src.read_json(base / ctx.d / "paper_control.json")
    if pc is None or not isinstance(pc.get("tiers"), dict) or not pc["tiers"]:
        last = src.last_dated_dir(base, ctx.d)
        return ctx.env("missing", source, reason="没有这一天的纸面对照" + (f"（最近一次是 {last}）" if last else ""))
    alias = tier_alias(pc["tiers"])
    tiers = {alias[k]: {f: t.get(f) for f in PAPER_FIELDS} | {"n": t.get("n_days")} for k, t in sorted(pc["tiers"].items())}
    ends = {t.get("end") for t in tiers.values()}
    notes = [scrub(x) for x in (pc.get("index_note"), "纸面账户是模拟账户，不是任何人的真实账户；窗口很短，只作描述，不作结论") if x]
    doc = ctx.env("ok", source, data={"tiers": tiers, "tier_note": "三档纸面账户用化名，按规模从小到大排"}, notes=notes)
    if ends != {ctx.d}:
        old = min(str(x) for x in ends)
        return doc | {"status": "stale", "as_of": old, "reason": f"纸面账本停在 {old}，不是 {ctx.d}"}
    return doc


# ---------------------------------------------------------------------------- 研究层（research/）
def _freeze_state(ev: dict) -> str:
    if not ev.get("backfilled"):
        return "实时冻结"
    return "重算版" if ev.get("reconstructed") else "补建"


def section_doc(ctx: Ctx, section: str) -> dict:
    ch = ctx.chain
    if not ch["exists"]:
        return ctx.env("missing", SRC_FREEZE, reason="没有决策账本，这一段没有冻结")
    if not ch["hash_ok"]:
        return ctx.env("failed", SRC_FREEZE, reason="决策账本的链校验没有通过，不从它渲染卡片")
    evs = [r for r in ch["rows"] if r.get("kind") == "freeze" and r.get("decision_date") == ctx.d and r.get("section") == section]
    ev = next((r for r in evs if r.get("status") == "ok"), None)
    if ev is None:
        return ctx.env("missing", SRC_FREEZE, reason="这一段在冻结时缺来源，没有冻结" if evs else "这一段还没有冻结", labels=["未冻结"])
    drift = any(r.get("kind") == "drift" and r.get("decision_date") == ctx.d and r.get("section") == section for r in ch["rows"])
    state = _freeze_state(ev)
    ref = {"ref_kind": "freeze", "ref": ev["hash"][:16]}
    deadline = iso(close_of(ctx.cal.next_session(ctx.d)))
    common = ("item_id", "section", "ticker", "name", "action", "side_class", "rationale", "evidence_ids", "rationale_sha256", "decision_date")
    cards = [{"item_id": it["item_id"], "section": section, "view_ref": ref, "freeze_state": state, "drift": drift, "ticker": it.get("ticker"),
              "name": it.get("name"), "action": it.get("action"), "side_class": it.get("side_class"), "rationale": it.get("rationale"),
              "evidence_count": len(it.get("evidence_ids") or []), "labels": [] if state == "实时冻结" else [state],
              "result_visible_at": ev["result_visible_at"], "act_deadline": deadline,
              "detail": {k: v for k, v in it.items() if k not in common}} for it in ev.get("items", [])]
    data = {"section": section, "decision_date": ctx.d, "view_ref": ref, "freeze_hash": ev["hash"], "frozen_at": ev["frozen_at"],
            "freeze_state": state, "drift": drift, "result_visible_at": ev["result_visible_at"], "act_deadline": deadline,
            "card_id": f"card:{ctx.d}:{section}" if section in MERGED_CARD else None, "n_items": len(cards), "cards": cards,
            "context": ev.get("context") or {}}
    notes = ["冻结之后来源变过，这里显示的仍是冻结时的版本"] if drift else []
    return ctx.env("ok", SRC_FREEZE, data=data, labels=[] if state == "实时冻结" else [state], notes=notes)


def veto_doc(ctx: Ctx) -> dict:
    """否决段页面只给只数，不逐条展示（事后改动 8）。"""
    doc = section_doc(ctx, "veto")
    if doc["status"] not in ("ok", "stale"):
        return doc
    keep = ("section", "decision_date", "view_ref", "frozen_at", "freeze_state", "drift", "n_items")
    return doc | {"data": {k: doc["data"][k] for k in keep}}


# ---------------------------------------------------------------------------- 汇总
def build_trees(ctx: Ctx) -> tuple[dict, list[dict]]:
    """返回 ({树: {相对路径: 文件}}, 被隐私闸拦下的清单)。"""
    raw = {"judge": {"status.json": judge_status(ctx), "calendar.json": judge_calendar(ctx), "regime.json": judge_regime(ctx),
                     "paper_summary.json": judge_paper(ctx)},
           "research": {name: section_doc(ctx, sec) for sec, name in CARD_SECTIONS.items()} | {"veto_summary.json": veto_doc(ctx)},
           "ops": {"health.json": health(ctx), "ledger.json": ledger_doc(ctx)}}
    trees: dict = {}
    blocked = []
    for t, docs in raw.items():
        trees[t] = {}
        for rel, doc in docs.items():
            trees[t][rel], hit = gate(doc)
            if hit:
                blocked.append({"tree": t, "path": rel, "where": hit})
    return trees, blocked
