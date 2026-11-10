"""把一个决策日展示给用户的动作冻结进账本（五段，每段每个决策日一次）.

只读现有产物。个人持仓库、个人目录一概不碰：paper_diagnosis 用纸面账本的成交重放，premarket 不传账户。
所有字段走白名单，理由走 privacy.scrub；账户金额只在内存里用来算比例，不落盘。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.privacy import PrivacyError, scrub, scrub_tree, text_sha256
from quantmind.v2.decision_ledger.timing import Calendar, close_of, iso
from quantmind.v2.research_root import Pick, claude_root, memo_usable, pick

OUT = Path("/home/lenovo/projects/quantmind/data/line_a_v2")
REPO = Path(__file__).resolve().parents[3]
SECTIONS = ("paper_orders", "veto", "brain", "premarket", "paper_diagnosis")   # 便宜的在前：快到截止时先保住能保住的
CATCHUP_TD = 10

# 动作 → (side_class, trade_side)。trade_side = none 表示不是一笔交易（否决、回避、提示），打分时只看停牌
DIAG_SIDE = {"坚定持有": ("hold", "none"), "分批止盈": ("sell", "sell"), "止损卖出": ("sell", "sell"), "逻辑证伪清仓": ("sell", "sell"),
             "换股调仓": ("sell", "sell"), "弱转强加仓": ("buy", "buy")}
BRAIN_SIDE = {"avoid_new_buy": ("sell", "none"), "review_holding": ("sell", "none"), "caution": ("risk", "none")}


class BackfillRefusedError(RuntimeError):
    pass


@dataclass
class Frozen:
    status: str = "ok"
    items: list = field(default_factory=list)
    context: dict = field(default_factory=dict)
    source: dict = field(default_factory=dict)
    reason: str | None = None
    computed: bool = False            # True = 冻结时现算（补建时就是 reconstructed）
    shown_to_user: bool = True
    source_mode: str | None = None


def missing(reason: str) -> Frozen:
    return Frozen(status="missing", reason=reason)


def make_item(d: str, section: str, ticker: str, action: str, side_class: str, trade_side: str, *, name=None, rationale=None,
              confidence=None, evidence_ids=(), suffix: str | None = None, **extra) -> dict:
    iid = f"{d}:{section}:{ticker}:{action}" + (f":{suffix}" if suffix else "")
    return {"item_id": iid, "decision_date": d, "section": section, "ticker": ticker, "name": scrub(name), "action": action,
            "side_class": side_class, "trade_side": trade_side, "rationale": scrub(rationale),
            "rationale_sha256": text_sha256(rationale), "confidence": confidence,
            "evidence_ids": [scrub(str(x)) for x in evidence_ids if x], **scrub_tree(extra)}


def file_source(p: Path, root: Path) -> dict:
    data = p.read_bytes()
    return {"kind": "file", "path": str(p.relative_to(root)), "sha256": hashlib.sha256(data).hexdigest(),
            "mtime": iso(datetime.fromtimestamp(p.stat().st_mtime, UTC))}


def code_version() -> str | None:
    r = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() or None


def _ratio(v, eq):
    return None if v is None or not eq else round(float(v) / float(eq), 6)


def tier_alias(keys) -> dict:
    """资金档 → 化名。账本里不出现 aum_*。"""
    return {k: f"paper_{chr(97 + i)}" for i, k in enumerate(sorted(keys))}


# ---------------------------------------------------------------------------- 默认数据源
def default_veto_dir(out: Path) -> Path:
    from quantmind.v2.pillars.common import load_cfg as pillars_cfg
    from quantmind.v2.premarket.build import load_cfg
    rule = load_cfg()["inputs"].get("pillars_rule_version") or pillars_cfg()["rule_version"]
    return out / "v2/pillars/scores" / rule


def default_names() -> dict:
    import pandas as pd

    from quantmind.v2.pillars.common import LAKE
    p = LAKE / "stock_basic_full.parquet"
    if not p.exists():
        return {}
    b = pd.read_parquet(p, columns=["ts_code", "name"])
    return dict(zip(b["ts_code"], b["name"], strict=True))


def default_plan(d: str) -> dict | None:
    """接口 /api/v2/premarket/{date} 不带账户时的同一份计划。"""
    from quantmind.v2.premarket.build import build_plan, load_inputs
    inp = load_inputs(d)
    if inp.scores is None and inp.regime is None:
        return None
    return build_plan(inp)


def default_paper_diag(d: str, tiers: dict, out: Path) -> tuple[dict, str]:
    """纸面账本的成交重放成持仓，跑 B4 诊断。全程在内存里，不经过 HoldingsStore。

    tiers = {资金档: {"boards": [...]}}；返回 ({化名: 诊断结果}, 输入指纹)。纸面账本停在别的日期时抛 LookupError。
    """
    import pandas as pd

    from quantmind.v2.exits.config import load_config
    from quantmind.v2.exits.context import Deps
    from quantmind.v2.exits.diagnose import diagnose_valuation
    from quantmind.v2.exits.sanity import ledger_txns
    from quantmind.v2.holdings.refdata import load_refdata
    from quantmind.v2.holdings.valuation import value_account
    dirs = {k: out / "ledger" / f"formal_{k}" for k in tiers}
    alias = tier_alias(tiers)
    for k, p in dirs.items():
        end = json.loads((p / "meta.json").read_text(encoding="utf-8")).get("end")
        if end != d:
            raise LookupError(f"纸面账本 {alias[k]} 停在 {end}，不是 {d}")
    h = hashlib.sha256()
    cfg = load_config(style="均衡")
    ref = load_refdata()
    deps = Deps.default(cfg, ref=ref)
    day = pd.Timestamp(d)
    prices = deps.prices_fn(day)
    res = {}
    for k, p in sorted(dirs.items()):
        raw = (p / "trades.parquet").read_bytes()
        h.update(raw)
        txns = ledger_txns(pd.read_parquet(p / "trades.parquet"))
        v = value_account({t: [x for x in tx if pd.Timestamp(x["trade_date"]) <= day] for t, tx in txns.items()}, day, prices, ref)
        nav = pd.read_parquet(p / "daily.parquet", columns=["date", "equity"])
        eq = nav.loc[pd.to_datetime(nav["date"]) == day, "equity"]
        acct = {"name": alias[k], "style_preference": "均衡", "boards": tiers[k].get("boards"), "capital": float(eq.iloc[0]) if len(eq) else None}
        res[alias[k]] = diagnose_valuation(v, acct, day, cfg, deps)
    return res, h.hexdigest()


@dataclass
class Sources:
    out: Path = OUT
    claude_out: Path | None = None    # Claude 临时研究 / 大脑的根；None = out 同级的 <out 的名字>_claude（事后改动 17）
    plan_fn: Callable = default_plan
    paper_diag_fn: Callable = default_paper_diag
    veto_dir_fn: Callable = default_veto_dir
    names_fn: Callable = default_names
    _names: dict | None = None

    def names(self) -> dict:
        if self._names is None:
            self._names = self.names_fn()
        return self._names

    def formal_path(self, d: str) -> Path:
        return self.out / "formal" / d / "report.json"

    def veto_path(self, d: str) -> Path:
        return self.veto_dir_fn(self.out) / f"{d}.veto.parquet"

    def memo_path(self, d: str) -> Path:
        """主根里的备忘路径。实际读哪个根用 memo_pick。"""
        return self.out / "research/daily" / d / "brain_memo.json"

    def claude_root(self) -> Path:
        return self.claude_out if self.claude_out is not None else claude_root(self.out)

    def memo_pick(self, d: str) -> Pick:
        """d 的大脑备忘取哪个根里的那份：先主根，后 Claude 根（只对生效日及以后），见 research_root。"""
        return pick(d, "brain_memo.json", self.out, claude=self.claude_root(), usable=memo_usable)

    def source_root(self, name: str | None) -> Path | None:
        """冻结记录里 source.root → 目录。没有 root 的记录（主根，含全部旧记录）是 out；不认识的名字返回 None。"""
        if name is None:
            return self.out
        return self.claude_root() if name == self.claude_root().name else None


# ---------------------------------------------------------------------------- 五段
def sec_paper_orders(d: str, src: Sources) -> Frozen:
    p = src.formal_path(d)
    if not p.exists():
        return missing(f"没有 formal/{d}/report.json（当天正式日报没生成）")
    rep = json.loads(p.read_text(encoding="utf-8"))
    if rep.get("as_of") != d:
        return missing(f"report.json 的 as_of 是 {rep.get('as_of')}，不是 {d}")
    alias = tier_alias(rep["tiers"])
    merged: dict = {}
    for key, t in sorted(rep["tiers"].items()):
        eq = t.get("equity")
        for o in t.get("orders_next_open") or []:
            side, tk = o["side"], o["ticker"]
            m = merged.setdefault((tk, side), {"name": o.get("name"), "ranks": {}, "ratios": {}, "decided": o.get("decided")})
            m["ranks"][alias[key]] = o.get("rank_in_target")
            m["ratios"][alias[key]] = _ratio(o.get("est_value"), eq)
    items = []
    for (tk, side), m in sorted(merged.items()):
        ranks = [r for r in m["ranks"].values() if r is not None]
        why = (f"ENS20 目标第 {min(ranks)} 名，下一开盘买入" if side == "buy" and ranks else
               "下一开盘买入" if side == "buy" else "跌出目标或调仓减持，下一开盘卖出")
        items.append(make_item(d, "paper_orders", tk, side, "buy" if side == "buy" else "sell", "buy" if side == "buy" else "sell",
                               name=m["name"], rationale=why, evidence_ids=[f"formal:{d}"], tiers=m["ratios"], ranks=m["ranks"],
                               decided=m["decided"]))
    return Frozen(items=items, source=file_source(p, src.out), source_mode=rep.get("mode"),
                  context={"today_is_rebalance": rep.get("today_is_rebalance"), "next_rebalance": rep.get("next_rebalance"),
                           "kill_switch": rep.get("kill_switch"), "tiers": sorted(alias.values()),
                           "ratio_note": "tiers 是委托占该纸面账户总资产的比例（按决策日收盘估算）；0 表示股数取整后为零，委托不会成交"})


def sec_veto(d: str, src: Sources) -> Frozen:
    import pandas as pd
    p = src.veto_path(d)
    if not p.exists():
        return missing(f"没有 {d} 的否决表")
    v = pd.read_parquet(p, columns=["ticker", "rule", "evidence_id"])
    names = src.names()
    items = []
    for (tk, rule), g in sorted(v.groupby(["ticker", "rule"], sort=True)):
        items.append(make_item(d, "veto", tk, rule, "sell", "none", name=names.get(tk), rationale=f"四维否决规则 {rule} 命中",
                               evidence_ids=list(g["evidence_id"])))
    return Frozen(items=items, source=file_source(p, src.out), shown_to_user=False,
                  context={"display_note": "页面没有逐条展示：盘前计划只折叠显示“没进候选的（按原因）”的只数和几个例子，接口和助手可按单只查"})


BRAIN_STATUS_FIELDS = ("provider", "model", "effort", "series")     # Claude 根的 brain_status.json 里只取这四个，其余（费用、路径）不取


def _brain_source(p: Path, root: Path) -> dict:
    try:
        st = json.loads(p.with_name("brain_status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = None
    st = st if isinstance(st, dict) else {}
    return {"root": root.name} | {k: scrub(st[k]) if isinstance(st.get(k), str) else None for k in BRAIN_STATUS_FIELDS}


def sec_brain(d: str, src: Sources) -> Frozen:
    pk = src.memo_pick(d)
    p = pk.path
    if p is None:
        return missing(f"没有 research/daily/{d}/brain_memo.json（大脑当天没有运行）")
    where = "" if pk.is_primary else f"（{pk.root.name} 根）"
    memo = json.loads(p.read_text(encoding="utf-8"))
    if memo.get("as_of") != d:
        return missing(f"brain_memo{where} 的 as_of 是 {memo.get('as_of')}，不是 {d}")
    names = src.names()
    items = []
    for i, f in enumerate(memo.get("flags") or []):
        a = f.get("action", "")
        if a not in BRAIN_SIDE:
            raise ValueError(f"未知的大脑动作：{a}")
        items.append(make_item(d, "brain", f["ticker"], a, *BRAIN_SIDE[a], name=names.get(f["ticker"]), rationale=f.get("reason"),
                               confidence=f.get("confidence"), evidence_ids=f.get("evidence_ids") or [],
                               suffix=None if not any(x.get("ticker") == f["ticker"] and x.get("action") == a for x in memo["flags"][:i]) else str(i)))
    context = {"summary": scrub(memo.get("summary")), "market_view": scrub(memo.get("market_view")),
               "n_questions_for_user": len(memo.get("questions_for_user") or []),
               "confidence_note": "大脑标记的源里没有 confidence 字段时存 null，不估算"}
    if pk.is_primary:                      # 主根：记录与事后改动 17 之前逐字段相同
        return Frozen(items=items, source=file_source(p, src.out), context=context)
    # Claude 根（Haiku 临时大脑，序列 T-056-H）：记下来源根和模型；它的标记不进日报，网页也只读主根，所以没有展示过
    return Frozen(items=items, source=file_source(p, pk.root) | {"root": pk.root.name}, shown_to_user=False,
                  context=context | {"brain_source": _brain_source(p, pk.root),
                                     "display_note": "来自 Claude 临时大脑的根：日报和网页都不展示这些标记"})


def sec_premarket(d: str, src: Sources) -> Frozen:
    if not (src.veto_path(d).parent / f"{d}.parquet").exists():
        return missing(f"没有 {d} 的四维评分，盘前计划生成不了候选")
    plan = src.plan_fn(d)
    if plan is None:
        return missing(f"{d} 既没有态势标注也没有四维评分")
    if not (plan.get("regime") or {}).get("state"):       # 评分先落地、态势后落地：这时冻结会把缺态势的计划锁死，等下次
        return missing("盘前计划还没有当日态势：" + "；".join(plan.get("notes") or []))
    cands = plan.get("candidates") or {}
    items = []
    for r in cands.get("rows") or []:
        ens = r.get("ens") or {}
        entry = r.get("entry") or {}
        items.append(make_item(d, "premarket", r["ticker"], "candidate", "buy", "buy", name=r.get("name"),
                               rationale="；".join(x["text"] for x in r.get("logic") or []) or None,
                               evidence_ids=r.get("evidence_ids") or [], rank=r.get("rank"), industry=r.get("industry"),
                               composite=r.get("composite"), composite_label=r.get("composite_label"),
                               weight=(r.get("sizing") or {}).get("weight"), weight_binding=(r.get("sizing") or {}).get("binding"),
                               entry_low=entry.get("low"), entry_high=entry.get("high"), stop=(r.get("stop") or {}).get("stop"),
                               ens_pct=ens.get("pct"), risk_flags=[{"kind": x.get("kind"), "text": x.get("text")} for x in r.get("risks") or []]))
    reg, sty = plan.get("regime") or {}, plan.get("style") or {}
    context = {"view": "public_no_account", "version": plan.get("version"),
               "regime": {k: reg.get(k) for k in ("state", "state_cn", "raw_state_cn", "days_in_state", "evidence_id")},
               "style": {k: sty.get(k) for k in ("style", "exposure_cap", "why", "reason")},
               "excluded": {k: v.get("n") for k, v in (cands.get("excluded") or {}).items()}, "veto_count": cands.get("veto_count"),
               "candidates_reason": cands.get("reason"), "notes": plan.get("notes") or [], "ranking": cands.get("ranking")}
    context = scrub_tree(context)
    digest = hashlib.sha256(json.dumps({"i": items, "c": context}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return Frozen(items=items, context=context, computed=True, source={"kind": "computed", "fn": "premarket.build.build_plan", "sha256": digest})


def sec_paper_diagnosis(d: str, src: Sources) -> Frozen:
    p = src.formal_path(d)
    if not p.exists():
        return missing(f"没有 formal/{d}/report.json，无法确定纸面账户")
    rep = json.loads(p.read_text(encoding="utf-8"))
    tiers = {k: {"boards": t.get("boards")} for k, t in rep["tiers"].items()}
    try:
        diags, digest = src.paper_diag_fn(d, tiers, src.out)
    except LookupError as e:
        return missing(str(e))
    merged: dict = {}
    for al, res in sorted(diags.items()):
        for h in res.get("holdings") or []:
            m = merged.setdefault((h["ticker"], h["action"]), {"h": h, "tiers": {}})
            m["tiers"][al] = h.get("sell_fraction")
    items = []
    for (tk, act), m in sorted(merged.items()):
        if act not in DIAG_SIDE:
            raise ValueError(f"未知的诊断动作：{act}")
        h, lv = m["h"], m["h"].get("price_levels") or {}
        items.append(make_item(d, "paper_diagnosis", tk, act, *DIAG_SIDE[act], name=h.get("name"), rationale=h.get("reason"),
                               evidence_ids=h.get("evidence_ids") or [], tiers=m["tiers"], triggered_rules=h.get("triggered_rules") or [],
                               stop=lv.get("stop"), take_profit=lv.get("take_profit"), score_pct=(h.get("score") or {}).get("pct"),
                               swap_to=(h.get("swap") or {}).get("candidate")))
    return Frozen(items=items, computed=True, shown_to_user=False,
                  source={"kind": "computed", "fn": "exits.diagnose.diagnose_valuation", "sha256": digest},
                  context={"style": "均衡", "tiers_note": "tiers 是诊断给出的卖出比例；null 表示这个动作没有卖出比例",
                           "coverage_note": "同一套 B4 规则在纸面账户上的结果，没有页面展示过；个人账户的诊断按用户规定不进账本"})


EXTRACT = {"paper_orders": sec_paper_orders, "veto": sec_veto, "brain": sec_brain, "premarket": sec_premarket,
           "paper_diagnosis": sec_paper_diagnosis}


# ---------------------------------------------------------------------------- 冻结
def _index(rows: list[dict], d: str) -> tuple[dict, dict, set]:
    ok, last_missing, drift = {}, {}, set()
    for r in rows:
        if r.get("decision_date") != d:
            continue
        if r["kind"] == "freeze" and r["status"] == "ok":
            ok[r["section"]] = r
        elif r["kind"] == "freeze":
            last_missing[r["section"]] = r.get("reason")
        elif r["kind"] == "drift":
            drift.add(r["new_sha256"])
    return ok, last_missing, drift


def _check_drift(chain: Chain, d: str, sec: str, rec: dict, drift: set, src: Sources) -> None:
    """源文件在冻结后被重写：旧记录不动，追加一条 drift。只查文件型来源。"""
    s = rec.get("source") or {}
    if s.get("kind") != "file":
        return
    base = src.source_root(s.get("root"))   # 按冻结时记下的根找文件；没有 root 的旧记录在主根
    if base is None:
        return
    try:
        now_sha = hashlib.sha256((base / s["path"]).read_bytes()).hexdigest()
    except OSError:                         # 删了、变成目录、读不了：这是附带检查，不能挡住冻结
        return
    if now_sha != s["sha256"] and now_sha not in drift:
        chain.append({"kind": "drift", "key": f"drift:{d}:{sec}:{now_sha}", "decision_date": d, "section": sec,
                      "old_sha256": s["sha256"], "new_sha256": now_sha, "note": "源文件在冻结后变了，账本保留冻结时的版本"})


def check_recent_drift(chain: Chain, cal: Calendar, src: Sources, latest: str) -> None:
    """最近 CATCHUP_TD 个交易日冻结过的文件型来源，只读比对，不重算。生产补跑会重写过去几天的文件。"""
    i = cal.index(latest)
    recent = set(cal.days[max(0, i - CATCHUP_TD + 1):i + 1])
    rows = chain.read()
    for d in sorted({r["decision_date"] for r in rows if r["kind"] == "freeze" and r["decision_date"] in recent}):
        ok, _miss, drift = _index(rows, d)
        for sec, rec in ok.items():
            _check_drift(chain, d, sec, rec, drift, src)


def _check_plan_drift(chain: Chain, d: str, sec: str, rec: dict, drift: set, src: Sources) -> None:
    """现算的盘前计划：截止之前再算一遍，和冻结版不同就追加 drift。冻结版不动。"""
    try:
        fr = EXTRACT[sec](d, src)
    except Exception:  # noqa: BLE001  这是附带检查，不能挡住冻结
        return
    sha = fr.source.get("sha256")
    if fr.status == "ok" and sha != rec["source"]["sha256"] and sha not in drift:
        chain.append({"kind": "drift", "key": f"drift:{d}:{sec}:{sha}", "decision_date": d, "section": sec, "old_sha256": rec["source"]["sha256"],
                      "new_sha256": sha, "note": "截止前重算的盘前计划与冻结版不同，账本保留冻结时的版本"})


def freeze_day(chain: Chain, cal: Calendar, src: Sources, d: str, *, allow_backfill: bool = False, sections=SECTIONS) -> dict:
    if not cal.is_trading(d):
        raise ValueError(f"{d} 不是交易日")
    now = chain.clock()
    if now <= close_of(d):
        raise ValueError(f"{d} 还没收盘，不能冻结")
    vis = cal.result_visible_at(d)
    if now >= vis and not allow_backfill:
        raise BackfillRefusedError(f"{d} 的结果已经可见（{iso(vis)}）；要补建就加 --allow-backfill，记录会标 backfilled=true")
    ok, last_missing, drift = _index(chain.read(), d)
    ver = code_version()
    out = {}
    for sec in sections:
        if sec in ok:
            _check_drift(chain, d, sec, ok[sec], drift, src)
            if sec == "premarket" and now < vis:
                _check_plan_drift(chain, d, sec, ok[sec], drift, src)
            out[sec] = "already"
            continue
        try:
            fr = EXTRACT[sec](d, src)
        except Exception as e:  # noqa: BLE001  一段出错不能挡住后面的段：冻结有时限
            fr = missing(f"{type(e).__name__}: {e}")
        base = {"kind": "freeze", "decision_date": d, "section": sec, "status": fr.status, "next_session": cal.next_session(d),
                "result_visible_at": iso(vis), "computed_at_freeze": fr.computed, "shown_to_user": fr.shown_to_user,
                "code_version": ver}
        if fr.status == "ok":
            try:
                chain.append(base | {"key": f"freeze:{d}:{sec}", "source_mode": fr.source_mode, "source": fr.source, "items": fr.items,
                                     "context": fr.context})
            except PrivacyError as e:
                fr = missing(str(e))
        if fr.status != "ok":
            reason = scrub(fr.reason)
            if last_missing.get(sec) != reason:
                chain.append(base | {"status": fr.status, "reason": reason})
        out[sec] = fr.status
    return out


def freeze_auto(chain: Chain, cal: Calendar, src: Sources) -> tuple[str, dict]:
    """冻结最新已收盘的决策日，并把账本起点之后有缺口的日子补上（补的都会是 backfilled=true）。"""
    now = chain.clock()
    latest = cal.latest_closed(now)
    rows = chain.read()
    seen = sorted({r["decision_date"] for r in rows if r["kind"] == "freeze"})
    todo = [latest]
    if seen:
        back = ([seen[0]] + cal.between(seen[0], latest))[-CATCHUP_TD:]
        done = {(r["decision_date"], r["section"]) for r in rows if r["kind"] == "freeze" and r["status"] == "ok"}
        todo = [x for x in back if x != latest and any((x, s) not in done for s in SECTIONS)] + [latest]
    res = {}
    for x in dict.fromkeys(todo):
        res[x] = freeze_day(chain, cal, src, x, allow_backfill=True)
    check_recent_drift(chain, cal, src, latest)
    return latest, res
