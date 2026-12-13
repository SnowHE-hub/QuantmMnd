"""三棵树的内容：judge/（裁判层）、research/（研究层）、ops/（站长运维，含结构化健康摘要）.

规矩：
- 每个文件都是通用外层结构；缺产物标 missing，不标 ok，不拿更早的数据顶替；
- 三棵树的字段都走白名单（research/ 的卡片见 whitelist.py：点名、带类型和范围），纸面资金档用化名，金额、股数、资金规模一概不取；
- judge/、research/ 的原因文字不带任务名、路径、预算；这些只进 ops/；
- research/ 的卡片只从主链的冻结事件渲染（增补 W9 第 3 条），版本用冻结事件哈希的前 16 位指认。
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger import users as us
from quantmind.v2.decision_ledger.freeze import tier_alias
from quantmind.v2.decision_ledger import privacy as pv
from quantmind.v2.decision_ledger.privacy import find_violation, scrub
from quantmind.v2.decision_ledger.report import did_valid, merged_did
from quantmind.v2.decision_ledger.timing import Calendar, close_of, iso, parse_ts
from quantmind.v2.mobile_export import sources as src
from quantmind.v2.mobile_export import whitelist as wl
from quantmind.v2.mobile_export.core import envelope, gate, with_staleness

REPO = Path(__file__).resolve().parents[3]
CAL_BACK = 60                       # 随快照下发的日历往回带多少个交易日
PAPER_FIELDS = ("account_ret", "control_ret", "account_minus_control", "account_max_dd", "control_max_dd", "avg_exposure",
                "pool_ew_ret", "full_hs300_ret", "n_days", "start", "end", "first_trade")
CARD_SECTIONS = {"premarket": "candidates.json", "paper_orders": "paper_orders.json", "brain": "brain.json"}
MERGED_CARD = frozenset({"paper_orders"})          # 增补 W13.2：只有这一段用合并卡
EXEMPT = frozenset({"brain", "regime_v4"})         # 不把整体结论拖下来的环节：大脑标记单列原因，影子态势没有进线上决策
SRC_FREEZE = "账本冻结事件"
DUE_TZ, DUE_TIME = "Australia/Sydney", "07:30"      # 执行计划 5.3：生产按时完成的日子，手机在悉尼 07:30 前显示正确数据日
TITLES = {"paper_orders": "纸面委托", "brain": "大脑标记", "premarket": "盘前候选", "veto": "否决"}
SRC_USER = "主链的冻结事件和站长的动作"
PARTIAL = "部分写入"
DECISION_DAYS = 30                                  # 决策日志往回带多少个交易日
DECISION_SECTIONS = ("paper_orders", "brain")       # 首页上要逐条或整卡决定的段；盘前候选不逐条决定
ACTION_CN = {"buy": "买入", "sell": "卖出", "avoid_new_buy": "回避新买入", "review_holding": "复核持仓", "caution": "留意风险", "candidate": "候选"}


STOCK_CODE_RE = re.compile(r"^([0-9]{6})\.(SH|SZ|BJ)\Z")      # 整串匹配：$ 会放过末尾的换行，所以用 \Z；\d 会认 Unicode 数字，所以写 [0-9]（事后改动 28.2）


def stock_code(ticker) -> str | None:
    """拼文字之前对代码的检查（事后改动 28.1）。卡片白名单只查形状和隐私闸，这里另外要求：恰好 6 位数字加 .SH/.SZ/.BJ；
    开头和交易所对得上；6 位数在号段表里。两张表都用隐私闸自己的（privacy._EXCHANGE_FIRST、privacy._CODE6），不另抄。
    过不了返回 None：当作没有代码。
    """
    m = STOCK_CODE_RE.match(ticker) if isinstance(ticker, str) else None
    if m is None:
        return None
    digits, ex = m.groups()
    if not digits.startswith(pv._EXCHANGE_FIRST[ex]) or not pv._CODE6.match(digits):
        return None
    return ticker


def stock_label(name: str | None, ticker: str | None) -> str:
    """导出拼文字时股票的写法（裁决 D9，预登记事后改动 28）：名称（代码.后缀），全角括号；缺哪样就只写另一样，两样都没有是空。

    调用方传进来的必须是过了卡片白名单的名称，和过了 stock_code 的代码（事后改动 28.1）。
    """
    if name and ticker:
        return f"{name}（{ticker}）"
    return name or ticker or ""


def decision_title(name: str | None, ticker: str | None, action: str | None) -> str:
    """决策日志一条的标题：`名称（代码.后缀） · 动作`；没有股票时只有动作。"""
    act = ACTION_CN.get(action, action or "")
    label = stock_label(name, ticker)
    return f"{label} · {act}" if label and act else label or act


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
    ledger_status: dict | None = None
    dropped: list = field(default_factory=list)      # 白名单丢掉的字段（只有位置和键名）
    user: dict | None = None                         # 站长自己的链 users/u01/（增补 W）；没有这条链时是 None
    log_start: str | None = None                     # cron.log 第一行的日期（悉尼）：对账里“未知”的下限
    chart_errors: list = field(default_factory=list)  # 图表序列出错的清单（只有异常类型名）：只给导出日志，不进任何导出文件（S1 增补 D1）
    export_errors: list = field(default_factory=list)  # 导出别处出错的清单（只有异常类型名），去处同上（S1 增补 E2）
    ledger_checked_cache: dict | None = None          # ledger_status 查过类型和形状的那一份（S1 增补 H1）：三处共用，错误只记一次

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
    ctx = Ctx(paths, cal, now, d, e, events, chain=src.read_chain(paths.ledger_dir), ledger_status=src.read_json(paths.ledger_dir / "status.json"),
              log_start=src.cron_log_start(paths) if events is not None else None)
    if (paths.ledger_dir / "users" / us.OWNER / "chain.jsonl").is_file():
        ctx.user = src.read_chain(paths.ledger_dir / "users" / us.OWNER)
    try:
        ctx.regime = src.regime_day(paths, d)
    except Exception as ex:  # noqa: BLE001  读坏了的文件不能挡住其余的导出；只记类型，不记内容；类型名只进导出日志（S1 增补 E2）
        ctx.regime_error = type(ex).__name__
        ctx.export_errors.append("态势标签 " + type(ex).__name__)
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
    """当日研究产物在哪个根：交给共用的 research_root.pick，这里不自己排顺序。不可用的（例如备忘的 as_of 不是当天）当作没有。"""
    pk = ctx.paths.research_pick(ctx.d, name)
    return pk.path if pk.usable else None


def _quota(st: dict | None) -> dict | None:
    """外部模型额度：只取已用、上限、到期日和是否触顶，不取调用明细和账本路径。"""
    if not st:
        return None
    return {"day_spent_usd": st.get("day_spent_usd"), "daily_cap_usd": st.get("daily_cap_usd"), "temporary_until": st.get("temporary_until"),
            "cap_stopped": bool(st.get("cap_stop")), "breach": bool(st.get("breach"))}


# 冻结任务（decision_ledger/freeze.py）会写的已知原因（S1 增补 F1）。整句匹配才原样显示；别的（异常的类型名和消息、路径、旧措辞……）
# 一律换成下面两句固定的人话之一，原文不下发；这是白名单，不是“像不像异常”的黑名单
_DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
FREEZE_REASONS = tuple(re.compile(p) for p in (
    rf"\A没有 formal/{_DAY}/report\.json（当天正式日报没生成）\Z",
    rf"\Areport\.json 的 as_of 是 (?:{_DAY}|None)，不是 {_DAY}\Z",
    rf"\A没有 {_DAY} 的否决表\Z",
    rf"\A没有 research/daily/{_DAY}/brain_memo\.json（大脑当天没有运行）\Z",
    rf"\A没有 {_DAY} 的四维评分，盘前计划生成不了候选\Z",
    rf"\A{_DAY} 既没有态势标注也没有四维评分\Z",
    rf"\A没有 formal/{_DAY}/report\.json，无法确定纸面账户\Z"))
FREEZE_NO_REGIME = "盘前计划还没有当日态势"            # 原句后面跟着计划里的备注，备注不可控：只显示这半句
FREEZE_ERROR = "这一段冻结时出了错，详情见电脑上的日志"
FREEZE_OTHER = "这一段没有冻结，原因见电脑上的日志"
# 大脑备忘取自 Claude 根时那一句带根名（freeze.py 写 pk.root.name）。根名位先整句取出来，再只认已知的根名（S1 增补 G1）：
# 导出配置的 Claude 根、和 research_root 按主根推出的缺省 Claude 根。不用字符类放行任意“像名字”的串
_BRAIN_AS_OF = re.compile(rf"\Abrain_memo(?:（(?P<root>[^（）]{{1,80}}) 根）)? 的 as_of 是 (?:{_DAY}|None)，不是 {_DAY}\Z")
_EXC_HEAD = re.compile(r"\A([A-Za-z_][A-Za-z0-9_]{0,60}):")      # freeze.py 出错时写“类型名: 消息”
_SECTION_KEY = re.compile(r"\A[a-z_]{1,20}\Z")


def known_claude_root_names(ctx: Ctx) -> set[str]:
    """冻结记录里可能出现的研究根名：导出配置的 Claude 根，和按主根推出的缺省 Claude 根（research_root.claude_root）。"""
    return {ctx.paths.research_claude.name, ctx.paths.default_claude.name}          # 增补 I：缺省根经 Paths 取


def freeze_reason(ctx: Ctx, section, text):
    """status.json 里一段的冻结原因 → 导出里显示的原因（S1 增补 F1）。不在已知句子里的，原文只记类型名进 ctx.export_errors。"""
    if text is None:
        return None
    if isinstance(text, str):
        if any(p.match(text) for p in FREEZE_REASONS):
            return text
        b = _BRAIN_AS_OF.match(text)
        if b and (b.group("root") is None or b.group("root") in known_claude_root_names(ctx)):
            return text
        if text.startswith(FREEZE_NO_REGIME + "："):
            return FREEZE_NO_REGIME
    m = _EXC_HEAD.match(text) if isinstance(text, str) else None
    name = section if isinstance(section, str) and _SECTION_KEY.match(section) else "某段"
    ctx.export_errors.append("账本冻结 " + name + " " + (m.group(1) if m else "原因不在已知句子里"))
    return FREEZE_ERROR if m else FREEZE_OTHER


# status.json 里 ledger_step 抄过来的其余字段：逐个查类型和形状（S1 增补 G3）。不合规就写成空，记进 export_errors，不抄原文
_DAY_ONLY = re.compile(rf"\A{_DAY}\Z")
_ISO_TIME = re.compile(rf"\A{_DAY}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}(?:\.[0-9]{{1,6}})?(?:Z|[+-][0-9]{{2}}:[0-9]{{2}})\Z")
LEDGER_STATUS_BAD = "账本的状态文件格式不对，详情见电脑上的日志"


def _count_ok(v) -> bool:
    return type(v) is int and 0 <= v <= 1000


def _flag_ok(v) -> bool:
    return isinstance(v, bool)


def _shape(ctx: Ctx, field_name: str, v, ok):
    """v 是空、或者过得了 ok：原样返回；否则返回空，记一条“账本状态 <字段> 格式不对”（字段名是代码里的常数）。"""
    if v is None or ok(v):
        return v
    ctx.export_errors.append("账本状态 " + field_name + " 格式不对")
    return None


def ledger_checked(ctx: Ctx, st: dict) -> dict:
    """status.json 的字段查过类型和形状的那一份（增补 G3，H1 抽出）。st 就是 ctx.ledger_status 时缓存在 ctx 上：
    ledger_step、ledger_doc、users_today 三处共用，export_errors 里每个字段只记一次。"""
    if st is ctx.ledger_status and ctx.ledger_checked_cache is not None:
        return ctx.ledger_checked_cache
    raw_secs = st.get("sections") if isinstance(st.get("sections"), dict) else {}
    secs = {k: v if isinstance(v, dict) else {} for k, v in raw_secs.items()}
    label = {k: k if isinstance(k, str) and _SECTION_KEY.match(k) else "某段" for k in secs}           # 段名显示前也查一遍
    shown = {k: freeze_reason(ctx, label[k], v.get("reason")) for k, v in secs.items()}          # 两处（reason、detail）用同一份
    day = _shape(ctx, "decision_date", st.get("decision_date"), lambda x: isinstance(x, str) and bool(_DAY_ONLY.match(x)))
    n_ok, n_sec = _shape(ctx, "n_ok", st.get("n_ok"), _count_ok), _shape(ctx, "n_sections", st.get("n_sections"), _count_ok)
    top_bad = (st.get("decision_date") is not None and day is None) or (st.get("n_ok") is not None and n_ok is None) or (
        st.get("n_sections") is not None and n_sec is None)
    drift = st.get("drift") or []
    drift = _shape(ctx, "drift", drift, lambda x: isinstance(x, list) and all(isinstance(s, str) and _SECTION_KEY.match(s) for s in x)) or []
    chain = st.get("chain") if isinstance(st.get("chain"), dict) else {}
    when = {k: _shape(ctx, "sections.at", v.get("at"), lambda x: isinstance(x, str) and bool(_ISO_TIME.match(x))) for k, v in secs.items()}
    stat = {k: _shape(ctx, "sections.status", v.get("status"), lambda x: x in ("ok", "missing")) for k, v in secs.items()}
    detail = {"decision_date": day, "n_ok": n_ok, "n_sections": n_sec, "drift": drift,
              "any_backfilled": _shape(ctx, "any_backfilled", st.get("any_backfilled"), _flag_ok),
              "verify_ok": _shape(ctx, "chain.verify_ok", chain.get("verify_ok"), _flag_ok),
              "run_at": _shape(ctx, "run_at", st.get("run_at"), lambda x: isinstance(x, str) and bool(_ISO_TIME.match(x))),
              "sections": {label[k]: {"status": stat[k], "at": when[k],
                                      "backfilled": _shape(ctx, "sections.backfilled", v.get("backfilled"), _flag_ok),
                                      "reconstructed": _shape(ctx, "sections.reconstructed", v.get("reconstructed"), _flag_ok),
                                      "n_items": _shape(ctx, "sections.n_items", v.get("n_items"), _count_ok), "reason": shown[k]}
                           for k, v in secs.items()}}
    views = st.get("views") if isinstance(st.get("views"), dict) else {}
    out = {"detail": detail, "top_bad": top_bad, "at": max((x for x in when.values() if x), default=None), "secs": secs, "label": label,
           "shown": shown, "stat": stat, "views_n": _shape(ctx, "views.n", views.get("n"), lambda x: type(x) is int and 0 <= x <= 10**6)}
    if st is ctx.ledger_status:
        ctx.ledger_checked_cache = out
    return out


def ledger_step(ctx: Ctx, st: dict | None) -> dict:
    if st is None:
        return _step(ctx, "ledger_freeze", "账本冻结", "missing", reason="读不到账本的 status.json")
    c = ledger_checked(ctx, st)
    detail, top_bad, at, secs, label, shown, stat = c["detail"], c["top_bad"], c["at"], c["secs"], c["label"], c["shown"], c["stat"]
    day, n_ok, n_sec = detail["decision_date"], detail["n_ok"], detail["n_sections"]
    if top_bad:
        return _step(ctx, "ledger_freeze", "账本冻结", "failed", arrived_at=at, reason=LEDGER_STATUS_BAD, detail=detail)
    if day != ctx.d:
        return _step(ctx, "ledger_freeze", "账本冻结", "missing", reason=f"账本还没有冻结 {ctx.d}（冻结在夜间生产之后单独运行）",
                     last_available=day, detail=detail)
    if detail["verify_ok"] is False:
        return _step(ctx, "ledger_freeze", "账本冻结", "failed", arrived_at=at, reason="账本自己的链校验没有通过", detail=detail)
    bad = sorted(k for k in secs if stat[k] != "ok")
    if st.get("all_ok") is not True or bad:
        why = "；".join(f"{label[k]}：{shown[k] or '未冻结'}" for k in bad) or "有段没有冻结"
        return _step(ctx, "ledger_freeze", "账本冻结", "missing", arrived_at=at, reason=f"{n_ok}/{n_sec} 段冻结。{why}", detail=detail)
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
        steps.append(_step(ctx, "regime", "市场态势", "failed", reason=REGIME_ERROR))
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

    steps.append(ledger_step(ctx, ctx.ledger_status))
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
    done = [x for x in ctx.events or [] if x["kind"] == "done"]
    last = max(done, key=lambda x: x["date"]) if done else None
    data = {"data_date": d, "expected_data_date": ctx.e, "stale_trading_days": len(ctx.cal.between(d, ctx.e)),
            "last_success": None if last is None else {"date": last["date"], "at": last["at"]},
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
    chk = ledger_checked(ctx, ctx.ledger_status) if ctx.ledger_status is not None else None      # 增补 H1：只用查过的值
    data = {"n": len(rows), "head": rows[-1]["hash"] if rows else None, "head_recorded_at": rows[-1]["recorded_at"] if rows else None,
            "by_kind": dict(Counter(r.get("kind") for r in rows)), "hash_ok": ch["hash_ok"], "errors": ch["errors"][:5], "partial_tail": ch["partial_tail"],
            "n_drift": sum(r.get("kind") == "drift" for r in rows), "n_user_action": sum(r.get("kind") == "user_action" for r in rows),
            "status_verify_ok": chk and chk["detail"]["verify_ok"], "status_run_at": chk and chk["detail"]["run_at"],
            "views_n": chk and chk["views_n"]}
    if not ch["hash_ok"]:
        return ctx.env("failed", "决策账本主链", reason="账本链的哈希复核没有通过：" + "；".join(ch["errors"][:3]))
    if verify_failed(ctx):
        return ctx.env("failed", "决策账本主链", reason="账本自己的校验（verify）没有通过；哈希是对得上的")
    names = sorted({scrub(x) for x in ctx.dropped})
    data["whitelist_dropped"] = {"n": len(ctx.dropped), "fields": names[:50]}
    return ctx.env("ok", "决策账本主链（只读，复核了哈希）", data=data,
                   notes=["研究层卡片里有字段被白名单丢掉了，见 whitelist_dropped"] if ctx.dropped else [])


def verify_failed(ctx: Ctx) -> bool:
    """账本自己的 verify 明确说不通过。没跑过（None）不算不通过。"""
    return ctx.ledger_status is not None and ledger_checked(ctx, ctx.ledger_status)["detail"]["verify_ok"] is False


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
    data = {"days": days[i:], "through": days[-1],
            "due_rule": {"tz": DUE_TZ, "time": DUE_TIME, "day_offset": 1,
                         "text": "某个交易日的数据应在悉尼次日 07:30 前到齐；在那之前数据日落后一天不算过期"}}
    return ctx.env("ok", "交易日历（含未来）", as_of=ctx.e, data=data,          # 日历本身没有陈旧这回事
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
    if verify_failed(ctx):
        return ctx.env("failed", SRC_FREEZE, reason="决策账本自己的校验没有通过，不从它渲染卡片")
    evs = [r for r in ch["rows"] if r.get("kind") == "freeze" and r.get("decision_date") == ctx.d and r.get("section") == section]
    ev = next((r for r in evs if r.get("status") == "ok"), None)
    if ev is None:
        return ctx.env("missing", SRC_FREEZE, reason="这一段在冻结时缺来源，没有冻结" if evs else "这一段还没有冻结", labels=["未冻结"])
    drift = any(r.get("kind") == "drift" and r.get("decision_date") == ctx.d and r.get("section") == section for r in ch["rows"])
    state = _freeze_state(ev)
    ref = {"ref_kind": "freeze", "ref": ev["hash"][:16]}
    deadline = iso(close_of(ctx.cal.next_session(ctx.d)))
    common = ("item_id", "section", "ticker", "name", "action", "side_class", "rationale", "evidence_ids", "rationale_sha256", "decision_date",
              "trade_side")
    cards = []
    for it in ev.get("items", []):
        pub = wl.keep({k: it.get(k) for k in wl.CARD}, wl.CARD, ctx.dropped, f"{section}.card")
        detail = wl.keep({k: v for k, v in it.items() if k not in common}, wl.DETAIL.get(section, {}), ctx.dropped, f"{section}.detail")
        cards.append({"item_id": it["item_id"], "section": section, "view_ref": ref, "freeze_state": state, "drift": drift, **pub,
                      "evidence_count": len(it.get("evidence_ids") or []), "labels": [] if state == "实时冻结" else [state],
                      "result_visible_at": ev["result_visible_at"], "act_deadline": deadline, "detail": detail})
    data = {"section": section, "decision_date": ctx.d, "view_ref": ref, "freeze_hash": ev["hash"], "frozen_at": ev["frozen_at"],
            "freeze_state": state, "drift": drift, "result_visible_at": ev["result_visible_at"], "act_deadline": deadline,
            "card_id": f"card:{ctx.d}:{section}" if section in MERGED_CARD else None, "n_items": len(cards), "cards": cards,
            "context": wl.keep(ev.get("context"), wl.CONTEXT.get(section, {}), ctx.dropped, f"{section}.context")}
    notes = ["冻结之后来源变过，这里显示的仍是冻结时的版本"] if drift else []
    return ctx.env("ok", SRC_FREEZE, data=data, labels=[] if state == "实时冻结" else [state], notes=notes)


def veto_doc(ctx: Ctx) -> dict:
    """否决段页面只给只数，不逐条展示（事后改动 8）。"""
    doc = section_doc(ctx, "veto")
    if doc["status"] not in ("ok", "stale"):
        return doc
    keep = ("section", "decision_date", "view_ref", "frozen_at", "freeze_state", "drift", "n_items")
    return doc | {"data": {k: doc["data"][k] for k in keep}}


# ---------------------------------------------------------------------------- APP-B5：对账、记分牌、个股详情、复盘
RECONCILE_DAYS = 20
SRC_RECONCILE = "夜间更新的运行记录和账本的冻结事件"
CELLS = ("按时", "晚到", "补跑", "失败", "未运行", "未知")
M1_CONSTANTS = Path(__file__).resolve().parents[3] / "docs/v2/prereg/M1_constants.json"
SRC_SCOREBOARD = "预登记的常数文件（M1 前瞻判定）"
SCOREBOARD_NO_SOURCE = [
    {"object": "相对 Ridge 的增益", "reason": "没有机器可读的来源：结论只在 M1 材料的文字里"},
    {"object": "退出规则 X1 对 X0", "reason": "没有接：竞技场的确认性结论要读竞技场的批次产物，导出本阶段不读它"},
    {"object": "止损方案", "reason": "没有机器可读的来源：探索性结果只在 M1 材料的文字里"},
    {"object": "四维合成", "reason": "没有机器可读的来源：前瞻还没有判定文件"},
    {"object": "否决规则", "reason": "没有接：事件研究的结论在研究报告里，没有常数文件"},
    {"object": "大脑标记", "reason": "没有机器可读的来源"},
    {"object": "态势 v4", "reason": "没有机器可读的来源：影子运行，没有判定文件"},
]
STOCK_SECTIONS = ("premarket", "paper_orders", "brain")          # 否决段不逐条展示（事后改动 8），不进个股详情
PILLAR_CN = {"fundamental": "基本面", "events": "消息事件", "flow": "资金情绪", "price": "量价波动"}      # 与 pillars/spec.py 相同；这里不导入评分模块
VETO_CN = {"veto_investigation": "立案调查", "veto_audit_nonstd": "非标审计意见", "veto_st": "ST 或 *ST", "veto_holder_reduction": "大股东减持",
           "veto_unlock": "限售解禁", "veto_delisting_risk": "退市风险"}
SRC_PILLARS = "当日的四维评分文件（夜间生产算好的，不是冻结版）"
COMPOSITE_NOTE = "四维合成分是等权占位，未经验证"
DIRECTION_NOTE = "方向是常规解读，不是已验证的预测方向"
NO_RAW_VALUE = "子项的原值没有导出：导出不读子项的单位表，分不出哪些原值是价位，所以一律只给子项分、方向和贡献"
NO_PRICES = "这只票的走势图这次没有生成，暂时不画"
NO_PRICE_LAYER = "价位层只在持仓诊断里有，公开的个股详情没有"
NO_EVIDENCE = "证据编号没有导出：卡片的白名单只放条数"
# B5 到 C13 的原因（复盘恒为缺失）。C14 起 review_doc 改读 postmarket.public 的产物，不再用它；留着给旧测试和文档对照
NO_REVIEW = "复盘没有导出：复盘是桌面接口收到请求时现算的，磁盘上没有它的产物；导出不导入复盘的计算模块，也不替它算"
FEATURE_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}\Z")              # 驱动子项的名字；\Z 和 [0-9] 的理由同 whitelist（事后改动 28.3）
COVERAGE_N_RE = re.compile(r"^[0-9]{1,3}/[0-9]{1,3}\Z")          # 四维的可用子项数，例如 7/9
DRIVER = wl.record({"feature": wl.text(41, FEATURE_RE), "subscore": wl.num(0, 1), "direction": wl.integer(-1, 1),
                    "contribution": wl.num(-100, 100)})        # 驱动子项的白名单：没有 value（原值）


def reconcile_system(ctx: Ctx) -> dict:
    """judge/reconcile_system.json：最近 20 个交易日，系统承诺（产物在结果可见前到齐、各段冻结）对实际。一天一格。

    格子只取自运行日志和冻结事件，不推断：日志里没有这一天写“未运行”，说明不了是不是关机；日志够不着的日子写“未知”。
    """
    days = [x for x in ctx.cal.days if x <= ctx.e][-RECONCILE_DAYS:]
    first_logged = ctx.log_start                     # 日志第一行的日期，不是事件日期的最小值（Judge B5 的 C2）
    frz: dict = {}
    ledger_ok = bool(ctx.chain.get("hash_ok")) and not verify_failed(ctx)
    for r in (ctx.chain["rows"] if ledger_ok else []):
        if r.get("kind") == "freeze":
            f = frz.setdefault(r["decision_date"], {"sections": set(), "ok": 0, "backfilled": 0})
            f["sections"].add(r.get("section"))
            if r.get("status") == "ok":
                f["ok"] += 1
                f["backfilled"] += bool(r.get("backfilled"))
    cells = []
    for d in days:                   # 原因文字是固定的几句：裁判层不转述运行日志的原话（原话只进 ops/）
        vis = ctx.cal.result_visible_at(d)
        prod = production_state(ctx, d)
        det = prod["detail"]
        if ctx.events is None:
            cell, why = "未知", "读不到运行记录"
        elif prod["status"] == "missing" and (first_logged is None or d < first_logged):
            cell, why = "未知", "运行记录够不着这一天"
        elif prod["status"] == "ok":
            late = parse_ts(prod["arrived_at"]) >= vis
            started_late = bool(det.get("started_at")) and parse_ts(det["started_at"]) >= vis
            cell = "补跑" if late and started_late else "晚到" if late else "按时"
            why = {"补跑": "结果可见之后才开始运行", "晚到": "产物在结果可见之后才到齐"}.get(cell)
            if det.get("retried_after_failure"):
                why = "；".join(x for x in (why, "失败后重试成功") if x)
        elif prod["status"] == "failed":
            cell, why = "失败", "这一天的数据更新没有完成"
        elif prod["status"] == "missing":
            cell, why = "未运行", "运行记录里没有这一天"
        else:
            cell, why = "未知", "查不到这一天数据更新的状态（可能还在运行，或在等待）"
        f = frz.get(d) or {"sections": (), "ok": 0, "backfilled": 0}            # 链可信而这一天没有冻结事件：给 0；链不可信：给空
        cells.append({"date": d, "cell": cell, "reason": why, "arrived_at": prod["arrived_at"], "result_visible_at": iso(vis),
                      "frozen_ok": f["ok"] if ledger_ok else None, "frozen_sections": len(f["sections"]) if ledger_ok else None,
                      "frozen_backfilled": f["backfilled"] if ledger_ok else None})
    n = Counter(c["cell"] for c in cells)
    data = {"promise": ["每个交易日的产物在结果可见前到齐", "各段都冻结", "冻结是实时的，不是补建的"], "days": cells, "n_days": len(cells),
            "on_time": n["按时"], "by_cell": {k: n[k] for k in CELLS},
            "frozen_note": None if ledger_ok else "账本链读不了或校验没有通过，冻结情况没有给出",
            "cell_note": "“未运行”只说明运行记录里没有这一天，说明不了原因（关机、补跑没有发生等），所以不写成“关机”"}
    return ctx.env("ok", SRC_RECONCILE, as_of=ctx.e, data=data)


def scoreboard(ctx: Ctx) -> dict:
    """judge/scoreboard.json：只放预登记写定的东西。前瞻数不算、不显示；档位不由导出推断。"""
    c = src.read_json(M1_CONSTANTS)
    if not isinstance(c, dict) or not isinstance(c.get("objects"), dict):
        return ctx.env("missing", SRC_SCOREBOARD, reason="读不到预登记的常数文件")
    rows = []
    for name, o in sorted(c["objects"].items(), key=lambda kv: (str((kv[1] or {}).get("first_as_of") if isinstance(kv[1], dict) else ""), kv[0])):
        if not isinstance(o, dict):
            continue
        rows.append({"object": name, "horizon": o.get("horizon"), "forward_since": o.get("first_as_of"), "segment_weeks": o.get("segment_weeks"),
                     "looks_at_segments": o.get("looks"), "look_boundaries": o.get("z_look"), "research_ic": o.get("theta_R"),
                     "breakeven_ic": o.get("theta_BE"), "min_weeks_to_decide": o.get("d_min_weeks"),
                     "tier": None, "tier_note": "档位由判定报告给出，导出不推断；现在没有读到判定报告",
                     "forward": None, "forward_note": "前瞻数不显示：导出不计算前瞻标签；两次看点之间按预登记也不该显示",
                     "trials": None, "trials_note": "未计算"})
    # prereg 只给名字，不给文件路径（契约第 6 节）
    data = {"prereg": "M1 前瞻判定的预登记", "alpha_one_sided": c.get("alpha_one_sided"), "z_downgrade": c.get("z_downgrade"), "rows": rows,
            "not_available": SCOREBOARD_NO_SOURCE, "order_note": "按预登记写定的前瞻起点日期排（同一天按对象名），不按收益排"}
    return ctx.env("ok", SRC_SCOREBOARD, as_of=ctx.e, data=data)


# ---------------------------------------------------------------------------- 实验页（C15：judge/experiments.json，ex-1）
# 只读预登记目录里各文件的文件头和章节标题（docs/v2/prereg/C15_experiments_page.md 第 0 节和事后改动 1）：
# 预登记和结果文件都逐行读，只留文件头的行和标题行，正文读到就丢，摘录一律为空；
# U16 和文件头自述“未揭盲”的预登记不打开结果文件；结果标题里的数字换成 #，含数字的结论行不导出原文。不调用 git。
PREREG_DIR = REPO / "docs/v2/prereg"
SRC_EXPERIMENTS = "仓库里的预登记目录（只读文件头和章节标题）"
EX_SOURCE_NOTE = "只读预登记目录里各文件的文件头和章节标题；结果文件不读正文"
EX_STATUSES = ("进行中", "达标", "未达标", "未检测到", "未揭盲", "已偏离")
EX_UNPARSED = "状态未解析"
EX_BLINDED = "未揭盲，结果不可见"
EX_NO_RESULT = "尚无结果"
EX_CONCLUSION_DIGITS = "结论行里有数字，这一版只给状态"
EX_CONCLUSION_PRIVACY = "结论行没过隐私检查，不导出"
EX_TITLE_BLOCKED = "（这一节的标题没过隐私检查，不导出）"
EX_NO_TITLE = "（没有标题）"
EX_NEVER_READ_RESULTS = frozenset({"u16"})        # 规格 C15：生成器写死 U16 只读预登记，不读任何 U16 结果文件
EX_MAX_HEAD = 30                                  # 文件头（首个二、三级标题前）最多保留的行数（Judge P3-8）
EX_MAX, EX_MAX_SECTIONS, EX_TITLE_LEN, EX_CONCLUSION_LEN = 200, 60, 120, 80
# 状态关键词：按顺序找，第一个命中的定状态；“未达标”一类必须排在“达标”前面（预登记第 3 节）
EX_WORDS = (("未揭盲", ("未揭盲",)), ("已偏离", ("偏离",)), ("未检测到", ("未检测到",)),
            ("未达标", ("未达标", "不达标", "未通过", "不通过", "不合格", "未达到", "没有达到", "不成立")),
            ("达标", ("达标", "通过", "合格", "成立")), ("进行中", ("进行中",)))
EX_AMEND_HEADS = ("事后改动", "追加", "修订", "预登记修订")
EX_AMEND_BOXES = frozenset({"事后改动", "事后改动记录", "修订记录"})
EX_BEFORE_WORDS = ("代码", "实现", "计算", "结果", "调用")
EX_DIGITS = "0123456789０１２３４５６７８９"
EX_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,79}\Z")
EX_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-]{0,19}\Z")
EX_HEAD_RE = re.compile(r"^(#{1,3})[ \t]+(.+?)[ \t#]*\Z")          # 只认一到三级标题；四级以下当正文
EX_NUM_RE = re.compile(r"^([0-9]{1,3}(?:\.[0-9]{1,3})*)\.?(?:[ \t]+(.*))?\Z")
EX_DATE_RE = re.compile(r"^.*?(?:登记时间|登记日期|日期)[ \t]*[：:][ \t]*([0-9]{4}-[0-9]{2}-[0-9]{2})")
EX_COMMIT_RE = re.compile(r"^.*?(?:提交号|登记提交|预登记提交)[ \t]*[：:]?[ \t]*`?([0-9a-f]{7,40})(?![0-9a-zA-Z])")
EX_DEVIATION_RE = re.compile(r"^[-*>\s]*\**[ \t]*偏离[ \t]*\**[ \t]*[：:][ \t]*\**[ \t]*(有|是|无|否|没有)")
EX_CONCLUSION_RE = re.compile(r"^[-*>#\s]*\**[ \t]*[^：:\n]{0,12}?(?:结论|判定|状态)[ \t]*\**[ \t]*[：:][ \t]*\**[ \t]*(.+?)[ \t*]*\Z")


def _ex_mask(s: str) -> str:
    """数字（半角、全角）每一串换成一个 #"""
    out, prev = [], False
    for ch in s:
        if ch in EX_DIGITS:
            if not prev:
                out.append("#")
            prev = True
        else:
            out.append(ch)
            prev = False
    return "".join(out)


def _ex_clip(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def _ex_title(s: str) -> str:
    s = _ex_clip(s, EX_TITLE_LEN)
    if not s:
        return EX_NO_TITLE
    r = wl.text(EX_TITLE_LEN)(s)
    return EX_TITLE_BLOCKED if r is wl.DROP else r


def _ex_heading(line: str):
    """标题行 → (级别, 节号或 None, 去掉节号的标题, 原标题)；不是一到三级标题返回 None。"""
    m = EX_HEAD_RE.match(line)
    if m is None:
        return None
    raw = m.group(2).strip()
    n = EX_NUM_RE.match(raw)
    return (len(m.group(1)), n.group(1), (n.group(2) or "").strip(), raw) if n else (len(m.group(1)), None, raw, raw)


def _ex_first(lines: list, pat) -> str | None:
    for s in lines:
        m = pat.match(s)
        if m:
            return m.group(1)
    return None


def _ex_deviation(lines: list) -> bool | None:
    v = _ex_first(lines, EX_DEVIATION_RE)
    return None if v is None else v in ("有", "是")


def _ex_lines(p: Path) -> tuple:
    """预登记或结果文件：逐行读，只留第一个一级标题、文件头的行（第一个二、三级标题之前）和二、三级标题；
    正文行读到就丢，不进任何变量（预登记第 0 节第 3 条、事后改动 1）。代码块里的 # 不当标题。"""
    h1, head, heads, code = None, [], [], False
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if line.startswith("```"):
                code = not code
            h = None if code else _ex_heading(line)
            if h is not None and h[0] == 1:
                if h1 is None and not heads:
                    h1 = h[3]
                continue
            if h is not None:
                heads.append(h)
            elif not heads and len(head) < EX_MAX_HEAD:
                head.append(line)
    return h1, head, heads


def _ex_amendments(heads: list) -> list:
    """每节一个记号：0 普通；1 算一条事后改动；2 在事后改动里面但不算条数（容器标题本身、算过条的那一节下面更深的小节）。"""
    out, box, inside = [], None, None
    for lvl, _key, rest, _raw in heads:
        if box is not None and lvl <= box:
            box = None
        if inside is not None and lvl <= inside:
            inside = None
        if rest in EX_AMEND_BOXES:
            box, inside = lvl, None
            out.append(2)
        elif inside is not None:
            out.append(2)
        elif box is not None or any(rest.startswith(w) for w in EX_AMEND_HEADS):
            out.append(1)
            inside = lvl
        else:
            out.append(0)
    return out


def _ex_status(s: str) -> str | None:
    for status, words in EX_WORDS:
        if any(w in s for w in words):
            return status
    return None


def _ex_entry(ctx: Ctx, key: str, h1: str | None, head: list, secs: list, names: set) -> dict:
    xid = key.split("_")[0]
    title = h1 or key
    parts = [title.split(sep, 1) for sep in ("：", ":") if sep in title]
    if parts:
        title = sorted(parts, key=lambda kv: len(kv[0]))[0][1]
    title = _ex_title(title)
    if title in (EX_TITLE_BLOCKED, EX_NO_TITLE):
        title = key
    marks = _ex_amendments(secs)
    # 摘录一律为空（C15 预登记事后改动 1）：真实预登记的正文里有路径、异常类型名、测试金丝雀的原文；正文不读进导出
    pre = [{"key": h[1], "level": h[0], "title": _ex_title(h[2] or h[3]), "excerpt": None} for h in secs]
    dev = _ex_deviation(head)
    status, note, conclusion, cnote, rsecs = "进行中", None, None, None, []
    rname = key + "_results.md"
    if xid.lower() in EX_NEVER_READ_RESULTS or any("未揭盲" in s for s in (([h1] if h1 else []) + head)):
        result, rnote, status = "blinded", EX_BLINDED, "未揭盲"       # 不算结果文件的路径、不 stat、不打开
    elif rname not in names:
        result, rnote = "none", EX_NO_RESULT
    else:
        try:
            _h1, rhead, rheads = _ex_lines(PREREG_DIR / rname)
        except (OSError, ValueError) as ex:
            ctx.export_errors.append("结果文件 " + type(ex).__name__)
            result, rnote, note = "none", EX_NO_RESULT, EX_UNPARSED
        else:
            result, rnote = "visible", None
            line = _ex_first(rhead + [h[3] for h in rheads], EX_CONCLUSION_RE)
            got = _ex_status(line) if line is not None else None
            if got is None:
                note = EX_UNPARSED
            else:
                status = got
            if line is not None:
                c = _ex_clip(line.strip("* \t"), EX_CONCLUSION_LEN)
                if any(ch in EX_DIGITS for ch in c):
                    cnote = EX_CONCLUSION_DIGITS
                elif wl.text(EX_CONCLUSION_LEN)(c) is wl.DROP:
                    cnote = EX_CONCLUSION_PRIVACY
                else:
                    conclusion = c
            d2 = _ex_deviation(rhead)
            dev = True if dev is True or d2 is True else (False if dev is False or d2 is False else None)
            rsecs = [{"key": k, "level": lvl, "title": _ex_title(_ex_mask(rest or raw))} for lvl, k, rest, raw in rheads][:EX_MAX_SECTIONS]
    if status == "已偏离":
        dev = True
    return {"key": key, "id": xid, "title": title, "registered": _ex_first(head, EX_DATE_RE), "commit": _ex_first(head, EX_COMMIT_RE),
            "prereg_before_code": True if any("之前" in s and ("提交" in s or "登记" in s) and any(w in s for w in EX_BEFORE_WORDS) for s in head) else None,
            "status": status, "status_note": note, "conclusion": conclusion, "conclusion_note": cnote,
            "amendments": sum(1 for m in marks if m == 1), "deviated": dev, "result": result, "result_note": rnote,
            "prereg_sections": pre[:EX_MAX_SECTIONS], "result_sections": rsecs}


def experiments_doc(ctx: Ctx) -> dict:
    """judge/experiments.json（C15，ex-1）：预登记和结果放在一起列，失败的也在。按登记日期排（空的在后），不按状态或结论排。"""
    if not PREREG_DIR.is_dir():
        return ctx.env("missing", SRC_EXPERIMENTS, reason="读不到预登记目录")
    names = {p.name for p in PREREG_DIR.glob("*.md")}
    rows, unreadable = [], 0
    for name in sorted(names):
        if name.endswith("_results.md"):
            continue
        key = name[:-3]
        if EX_KEY_RE.match(key) is None or EX_ID_RE.match(key.split("_")[0]) is None:
            unreadable += 1
            continue
        try:
            h1, head, secs = _ex_lines(PREREG_DIR / name)
        except (OSError, ValueError) as ex:
            unreadable += 1
            ctx.export_errors.append("预登记 " + type(ex).__name__)
            continue
        rows.append(_ex_entry(ctx, key, h1, head, secs, names))
    rows = sorted(rows, key=lambda r: (r["registered"] is None, r["registered"] or "", r["key"]))[:EX_MAX]
    counts = {s: 0 for s in EX_STATUSES}
    for r in rows:
        counts[r["status"]] += 1
    data = {"format": "ex-1", "source_note": EX_SOURCE_NOTE, "statuses": list(EX_STATUSES), "counts": counts,
            "unparsed": sum(1 for r in rows if r["status_note"] == EX_UNPARSED), "unreadable": unreadable, "experiments": rows}
    return ctx.env("ok", SRC_EXPERIMENTS, as_of=ctx.e, data=data)


# ---------------------------------------------------------------------------- 擂台页（C16：judge/arena.json，ar-1）
# 只读 <data_root>/v2/arena/matrix/ 下最新一个有报告的批次（docs/v2/prereg/C16_arena_page.md 第 0–2 节）。
# 格式和常数照抄 quantmind/v2/arena/{store,report,matrix,kblock}.py，不导入 arena 包；leaderboard.json、report.md 不打开。
# 结论原文里嵌着资金档标签：换成“档位 A–D”，换完仍有金额样式就只给结论词。净值只给除以首日后的比值。
ARENA_SUBDIR = "v2/arena/matrix"                                     # arena.store.OUT / "matrix"
SRC_ARENA = "赛马竞技场最新一份矩阵报告的确认性结论，和五种风格各一次固定运行的净值比值"
AR_BATCH_RE = re.compile(r"^[0-9]{8}T[0-9]{6}\Z")                    # arena.store.BATCH_RE
AR_REPORT_RE = re.compile(r"^report_[0-9]{8}T[0-9]{6}(?:-[0-9]{1,3})?\Z")      # arena.report.build_report 的目录名
AR_STYLES = ("ENS", "DEF", "BAL", "AGG", "CON")                     # arena.matrix.MATRIX_STYLES，固定顺序，不按收益排
AR_IDS = ("C1", "C2", "C3", "C4")                                   # arena.matrix.CONFIRMATORY 的编号
AR_TIERS = ("档位 A", "档位 B", "档位 C", "档位 D")                   # 资金档的中性写法（预登记第 2 节）
AR_STATUSES = ("检测到正向差异", "未检测到正向差异", "无法进行可靠确认性推断")              # arena.kblock.decide 的三种结论词，原样导出
# kblock.decide 的第四种结论词是“检测到正向差异（执行稳…性未完成）”：含手机端禁用字，固定字符串里不写原文，
# 按前后缀和长度精确认出，导出成 AR_PENDING（kblock 的原文本来就写“暂不作最终结论”）。事后改动 3
AR_PENDING_HEAD, AR_PENDING_TAIL, AR_PENDING_LEN = "检测到正向差异（执行", "性未完成）", 17
AR_PENDING = "检测到正向差异（暂不作最终结论）"
AR_UNPARSED = "状态未解析"
AR_AMOUNT_RE = re.compile(r"(?s).*?(?:[万亿元¥￥]|[0-9]{4,}|本金|股数|金额|资金)")      # 事后改动 1：比 find_violation 多拦这四个词
AR_TEXT_WITHHELD = "结论原文没过导出检查，这一版只给结论词"
AR_NO_TEXT = "没有结论原文"
AR_TEXT_LEN, AR_MAX_POINTS = 200, 600
AR_CORRECTION = ("确认性检验只有 C1–C4 四项（ENS + X1 对 ENS + X0），单侧检验，四档 Holm step-down 控制族错误率不超过 5%；"
                 "其余组合是描述性结果，未校正多重比较，不作结论")
AR_FIXED_NOTE = "曲线最高的那条不代表更好，见结论"
AR_CURVE_NOTE = ("每种风格取同一组固定设置的一次运行：A 块、窗口 L、无退出规则（X0）、每 4 周调仓、相位 0、第一档的主 N（档位不导出）；"
                 "净值除以首日净值，以 1 为起点，每周取最后一个交易日")
AR_ORDER_NOTE = "风格按固定顺序排，不按收益排；没有名次"
AR_NO_RUN, AR_CHECKS_FAILED, AR_BAD_NAV = "这一批没有这一次运行", "会计核对不通过，不画", "净值读不出，不画"


def _ar_key(style: str) -> str:
    """matrix.ArenaConfig.key：A 块、窗口 L、X0、每 4 周、相位 0、matrix.TIERS 第一档及其主 N 和板块。五种风格同一档，彼此可比。"""
    return f"L_{style}_X0_n10_s4_p0_100000_main+chinext"


def _ar_latest(root: Path):
    """从新到旧找第一个有报告的批次，返回 (批次号, 报告目录)；都没有返回 None。读坏的报告不跳过：由调用方整份 failed。"""
    for b in sorted((p.name for p in root.iterdir() if p.is_dir() and AR_BATCH_RE.match(p.name)), reverse=True):
        reps = sorted(p.name for p in (root / b).iterdir() if p.is_dir() and AR_REPORT_RE.match(p.name)
                      and (p / "confirmatory.json").is_file() and (p / "report_meta.json").is_file())
        if reps:
            return b, root / b / reps[-1]
    return None


def _ar_count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _ar_conclusion(i: int, t) -> dict:
    if not isinstance(t, dict) or t.get("id") != AR_IDS[i]:
        raise ValueError("确认性检验的编号不对")
    status = t.get("status")
    if isinstance(status, str) and len(status) == AR_PENDING_LEN and status.startswith(AR_PENDING_HEAD) and status.endswith(AR_PENDING_TAIL):
        status = AR_PENDING
    elif status not in AR_STATUSES:
        status = AR_UNPARSED
    text, label, note = t.get("conclusion"), t.get("tier"), None
    if not isinstance(text, str) or not text:
        return {"id": AR_IDS[i], "tier": AR_TIERS[i], "status": status, "text": None, "text_note": AR_NO_TEXT}
    if isinstance(label, str) and label:
        text = text.replace(label, AR_TIERS[i])
    if AR_AMOUNT_RE.match(text) or find_violation({"text": text}) is not None:
        text, note = None, AR_TEXT_WITHHELD
    else:
        text = text[:AR_TEXT_LEN]
    return {"id": AR_IDS[i], "tier": AR_TIERS[i], "status": status, "text": text, "text_note": note}


def _ar_curve(ctx: Ctx, bdir: Path, style: str) -> dict:
    d = bdir / _ar_key(style)
    s = src.read_json(d / "summary.json")
    if not isinstance(s, dict) or not (d / "nav.parquet").is_file():
        return {"style": style, "points": None, "note": AR_NO_RUN}
    chk = s.get("checks")
    if not isinstance(chk, dict) or chk.get("passed") is not True:
        return {"style": style, "points": None, "note": AR_CHECKS_FAILED}
    try:
        import pandas as pd
        nav = pd.read_parquet(d / "nav.parquet", columns=["equity"])
        pairs = sorted(zip(pd.to_datetime(nav.index), [float(v) for v in nav["equity"].to_numpy()], strict=True))
        if not pairs or pairs[0][1] <= 0 or not all(math.isfinite(v) for _, v in pairs):
            return {"style": style, "points": None, "note": AR_BAD_NAV}
        weeks: dict = {}
        for day, v in pairs:
            weeks[day.strftime("%G-%V")] = (day.strftime("%Y-%m-%d"), v)          # 同一周后面的覆盖前面的：留最后一个交易日
        first, v0 = pairs[0][0].strftime("%Y-%m-%d"), pairs[0][1]
    except Exception as ex:  # noqa: BLE001  一条曲线读坏只影响这一条；类型名只进导出日志
        ctx.export_errors.append("擂台曲线 " + type(ex).__name__)
        return {"style": style, "points": None, "note": AR_BAD_NAV}
    pts = [[first, 1.0]] + [[day, round(v / v0, 4)] for day, v in weeks.values() if day != first]
    if not all(0 < pt[1] < 1000 for pt in pts):
        return {"style": style, "points": None, "note": AR_BAD_NAV}
    if len(pts) > AR_MAX_POINTS:
        pts = [pts[0]] + pts[len(pts) - AR_MAX_POINTS + 1:]
    return {"style": style, "points": pts, "note": None}


def arena_doc(ctx: Ctx) -> dict:
    """judge/arena.json（C16，ar-1）：先结论和试验次数，再曲线。不导出排行榜和近 20 日排名；资金档换成档位 A–D，不导出资金额。"""
    root = ctx.paths.data_root / ARENA_SUBDIR
    try:
        got = _ar_latest(root) if root.is_dir() else None
        if got is None:
            return ctx.env("missing", SRC_ARENA, reason="没有赛马矩阵的报告")
        b, rep = got
        conf, meta = src.read_json(rep / "confirmatory.json"), src.read_json(rep / "report_meta.json")
        if not isinstance(conf, dict) or not isinstance(meta, dict) or not isinstance(conf.get("tiers"), list) or len(conf["tiers"]) != len(AR_IDS):
            raise ValueError("报告的形状不对")
        conclusions = [_ar_conclusion(i, t) for i, t in enumerate(conf["tiers"])]
        curves = [_ar_curve(ctx, root / b, s) for s in AR_STYLES]
    except Exception as ex:  # noqa: BLE001  报告读坏了不拿更早的批次顶替；类型名只进导出日志
        ctx.export_errors.append("擂台 " + type(ex).__name__)
        return ctx.env("failed", SRC_ARENA, reason="赛马矩阵的报告读不出")
    ends = [c["points"][-1][0] for c in curves if c["points"]]
    through = max(ends) if ends else f"{b[:4]}-{b[4:6]}-{b[6:8]}"
    data = {"format": "ar-1", "conclusions": conclusions,
            "trials": {"registered": _ar_count(meta.get("n_registered")), "runs": _ar_count(meta.get("n_runs")), "confirmatory": len(conclusions)},
            "correction_note": AR_CORRECTION, "fixed_note": AR_FIXED_NOTE, "curves": curves, "curve_note": AR_CURVE_NOTE,
            "order_note": AR_ORDER_NOTE, "data_through": through}
    return ctx.env("ok", SRC_ARENA, as_of=through, data=data)


def stock_file(ticker: str) -> str:
    return "stock_" + ticker.lower().replace(".", "_") + ".json"


def pillars_rule_version() -> str | None:
    """盘前名单用的是哪一版四维评分：premarket.yaml 指定的，没指定就是 pillars.yaml 的当前版（与 premarket/build.py 同一条规则）。"""
    try:
        import yaml
        pm = yaml.safe_load((REPO / "configs/v2/premarket.yaml").read_text(encoding="utf-8")) or {}
        rv = (pm.get("inputs") or {}).get("pillars_rule_version")
        return str(rv or yaml.safe_load((REPO / "configs/v2/pillars.yaml").read_text(encoding="utf-8"))["rule_version"])
    except Exception:  # noqa: BLE001  读不到配置就当作没有评分文件，不猜
        return None


def _split(v) -> list[str]:
    return [x for x in v.split(",") if x] if isinstance(v, str) else []


# 出错时给人看的固定句子（S1 增补 E2）：ops/、research/ 都会原样显示在手机上，所以不带异常类型名和消息；类型名记进 ctx.export_errors
PILLARS_ERROR = "四维评分文件读不出来，四维拆解暂时不显示"
STOCK_ERROR = "这只股票的数据生成时出了错，暂时不显示；别的票不受影响"
REGIME_ERROR = "读取态势标签时出了错，详情见电脑上的导出日志"


def read_pillars(ctx: Ctx, tickers: list[str]) -> dict:
    """当日评分文件里这几只票的四维拆解。返回 {"status", "reason", "rows": {代码: 行}}。

    只读这几列、这几行；不读特征文件，不现算子项分。那一天没有评分文件就是没有，不拿更早的顶替，只说最近一份是哪天。
    """
    rv = pillars_rule_version()
    base = ctx.paths.data_root / "v2/pillars/scores" / (rv or "_")
    p = base / f"{ctx.d}.parquet"
    if rv is None or not p.is_file():
        last = max((x.stem for x in base.glob("2*.parquet") if x.stem < ctx.d and src.DATE_RE.match(x.stem)), default=None) if rv else None
        return {"status": "missing", "reason": f"{ctx.d} 没有四维评分文件" + (f"。最近一份是 {last}，不拿它顶替" if last else ""), "rows": {}}
    cols = ["in_pool", "industry_sw_l1", "composite_eqw", "veto_rules", "veto_unknown"]
    cols += [f"{k}_{p_}" for p_ in PILLAR_CN for k in ("score", "coverage", "n", "drivers")]
    try:
        import pandas as pd
        sc = pd.read_parquet(p, columns=cols)
        sc = sc.loc[[t for t in tickers if t in sc.index]]
    except Exception as ex:  # noqa: BLE001  只记类型，只进导出日志
        ctx.export_errors.append("四维评分 " + type(ex).__name__)
        return {"status": "failed", "reason": PILLARS_ERROR, "rows": {}}
    rows = {}
    for t, r in sc.iterrows():
        rec = {k: (None if v is None or (isinstance(v, float) and v != v) else v) for k, v in r.items()}
        rows[str(t)] = rec
    return {"status": "ok", "reason": None, "rows": rows}


class PillarShapeError(ValueError):
    """评分文件里某只票的某一格形状不对。只影响这只票，不挡住别的票和整份快照。"""


def _pillar_block(rec: dict | None, fail: dict) -> tuple[dict | None, str | None, list]:
    """一只票的四维拆解：(块, 不给块时的原因, 覆盖率不足的维度)。全部字段过白名单。"""
    if rec is None:
        return None, fail["reason"] if fail["status"] != "ok" else "这只票不在今天的研究池，四维评分不计算", []
    if not rec.get("in_pool"):
        return None, "这只票不在今天的研究池，四维评分不计算", []
    dims, thin = {}, []
    for p, cn in PILLAR_CN.items():
        score, cov = wl.num(-1, 101)(rec.get(f"score_{p}")), wl.num(0, 1)(rec.get(f"coverage_{p}"))
        n = wl.text(12, COVERAGE_N_RE)(rec.get(f"n_{p}"))
        try:
            raw = json.loads(rec[f"drivers_{p}"]) if isinstance(rec.get(f"drivers_{p}"), str) else None
        except ValueError:
            raw = None
        if raw is not None and not isinstance(raw, list):
            raise PillarShapeError(cn)                   # 驱动子项不是数组（对象、数）：这只票的四维拆解整个不给（Judge B5 的 C1）
        drivers = [d for d in (DRIVER(x) for x in (raw or [])[:3]) if d is not wl.DROP and d.get("feature")]
        score = None if score is wl.DROP else score
        if score is None:
            thin.append(cn)
        dims[p] = {"name": cn, "score": score, "coverage": None if cov is wl.DROP else cov, "n_available": None if n is wl.DROP else n,
                   "drivers": drivers if score is not None else [],
                   "reason": None if score is not None else "可用子项不足一半（覆盖率低于 50%），这一维不给分"}
    comp = wl.num(-1, 101)(rec.get("composite_eqw"))
    ind = wl.text(40)(rec.get("industry_sw_l1"))
    return {"industry_sw_l1": None if ind is wl.DROP else ind, "in_pool": True, "composite_eqw": None if comp is wl.DROP else comp,
            "composite_note": COMPOSITE_NOTE, "direction_note": DIRECTION_NOTE, "raw_value_note": NO_RAW_VALUE, "dims": dims}, None, thin


def stock_docs(ctx: Ctx, research: dict) -> dict:
    """research/stock_<代码>.json：今天出现在名单上的每只票一个文件，加一个目录 stocks.json（产品方案 5.2，契约 4.2）。

    “为什么在名单上”来自已经过白名单的冻结卡片（冻结时的版本）；四维拆解来自当日的评分文件（不是冻结版）。两者分开标来源。
    这棵树成员也可能读到：这里没有任何个人内容，我自己的记录在“我的”那棵树里。
    """
    by: dict = {}
    for sec in STOCK_SECTIONS:
        doc = research[CARD_SECTIONS[sec]]
        if doc["status"] not in ("ok", "stale"):
            continue
        for c in doc["data"]["cards"]:
            if c.get("ticker"):                              # 合并委托这类没有单一代码、或代码没过白名单的，不建个股文件
                by.setdefault(c["ticker"], []).append((sec, c))
    pil = read_pillars(ctx, sorted(by)) if by else {"status": "ok", "reason": None, "rows": {}}
    m1 = src.read_json(M1_CONSTANTS)
    system = ["产生盘前名单的模型，前瞻判定还没有结论；档位和看点见记分牌"]
    if isinstance(m1, dict) and m1.get("z_downgrade") is not None:
        system.append("降级线和下线线是预登记写定的，不由页面推断；数值见记分牌")
    out, index = {}, []
    for t in sorted(by):
        try:
            doc, entry = _stock_doc(ctx, t, by[t], pil, system)
        except Exception as ex:  # noqa: BLE001  一只票出错不能挡住别的票和整份快照（Judge B5 的 C1）；只记类型，只进导出日志
            ctx.export_errors.append("个股详情 " + t + " " + type(ex).__name__)
            doc = ctx.env("missing", SRC_FREEZE + "；" + SRC_PILLARS, reason=STOCK_ERROR)
            entry = {"ticker": t, "name": None, "file": stock_file(t), "sections": [sec for sec, _c in by[t]], "has_pillars": False}
        out[stock_file(t)] = doc
        index.append(entry)
    out["stocks.json"] = ctx.env("ok", SRC_FREEZE, data={"decision_date": ctx.d, "stocks": index,
                                                         "pillars_status": pil["status"], "pillars_reason": pil["reason"]})
    return out


def _stock_doc(ctx: Ctx, t: str, cards: list, pil: dict, system: list) -> tuple[dict, dict]:
    """一只票的个股详情和它在目录里的一行。"""
    rec = pil["rows"].get(t)
    try:
        block, why, thin = _pillar_block(rec, pil)
    except PillarShapeError as ex:
        dim = next((cn for cn in PILLAR_CN.values() if cn == str(ex)), "某")         # 只认四维的中文名，不照抄异常消息（S1 增补 E1）
        block, why, thin = None, f"评分文件里这只票“{dim}”一维的驱动子项格式不对，四维拆解没有给出", []
        rec = None
    flags = [f for sec, c in cards if sec == "premarket" for f in (c["detail"].get("risk_flags") or [])]
    brain = [{"action": c["action"], "rationale": c["rationale"], "item_id": c["item_id"]} for sec, c in cards if sec == "brain"]
    veto = None
    if block is not None:
        veto = {"hits": [{"rule": r, "name": VETO_CN.get(r, r)} for r in _split(rec.get("veto_rules")) if r in VETO_CN],
                "unknown": [{"rule": r, "name": VETO_CN.get(r, r)} for r in _split(rec.get("veto_unknown")) if r in VETO_CN],
                "note": "“无法核查”不算未命中"}
    data = {"ticker": t, "name": next((c["name"] for _s, c in cards if c.get("name")), None), "decision_date": ctx.d,
            "on_lists": [{"section": sec, "title": TITLES[sec], "item_id": c["item_id"], "view_ref": c["view_ref"], "action": c["action"],
                          "side_class": c["side_class"], "rationale": c["rationale"], "evidence_count": c["evidence_count"],
                          "freeze_state": c["freeze_state"], "detail": c["detail"]} for sec, c in cards],
            "on_lists_note": "以下是冻结时的版本", "evidence_note": NO_EVIDENCE,
            "pillars": block, "pillars_reason": why, "pillars_source": SRC_PILLARS,
            "wrong_if": {"system": system,
                         "stock": {"veto": veto, "veto_note": None if veto is not None else "没有当日评分，否决命中和无法核查项给不出",
                                   "thin_pillars": thin, "risk_flags": flags, "brain": brain},
                         "price": None, "price_note": NO_PRICE_LAYER,
                         "mine_note": "我写下的证伪条件在我自己的决策日志里，不在这个文件里"},
            "prices": None, "prices_note": NO_PRICES}
    doc = ctx.env("ok", SRC_FREEZE + "；" + SRC_PILLARS, data=data, labels=["待验证"] if block is not None else [],
                  notes=["“为什么在名单上”是冻结时的版本；四维拆解是当日评分文件，不是冻结版", COMPOSITE_NOTE])
    return doc, {"ticker": t, "name": data["name"], "file": stock_file(t), "sections": [sec for sec, _c in cards], "has_pillars": block is not None}


# ---------------------------------------------------------------------------- C14：复盘（预登记 C14_review_page.md 第 3 节，D1 事后改动 31）
# 读 postmarket.public 单独生成的产物 pr-1，逐字段核对后写成 rv-1。导出包不导入复盘的任何模块（包边界）。
# 产物里没有自由文字的原因：原因全是这里的固定句，按状态补。比率只由计数算，样本不到门槛不给比率。
REVIEW_SUBDIR = "v2/postmarket/review"
REVIEW_IN, REVIEW_OUT = "pr-1", "rv-1"
SRC_REVIEW = "盘后复盘的公开部分（夜间单独生成的产物，重算版）"
REVIEW_NOTE = "重算版，不是当时展示的那一版"            # 方案 5.4：块头固定写，一字不改
REVIEW_LABEL = "重算版"
REVIEW_FAILED = "复盘产物的格式不对，这一页暂时不显示，详情见电脑上的导出日志"
R_PERSONAL = "持仓诊断按你本人的持仓算，不进共享的研究层"
R_PREMARKET = "那天的盘前候选重算不出来，这一项没有评价"
R_FORMAL_EMPTY = "正式日报只有少数几天，这一项暂时是 0 条"      # 方案 5.4 的“委托评价为空”：现状
R_CALENDAR = "交易日历不够，这一期还评价不了"
R_RULES = "那天没有每日运行，规则命中算不出来"
R_ROLES = "那天没有研究角色的声明记录"
R_DAILY = "当天没有每日运行的产物"
R_WATCH = "和持仓有关的观察（止损距离、解禁、除权、定期报告）只在本机，不进共享的研究层"
REVIEW_BLOCKS = (("diagnosis", "持仓诊断"), ("premarket", "精选候选"), ("formal", "纸面委托"))
INDEX_CODE_RE = re.compile(r"^[0-9]{6}\.(SH|SZ|CSI)\Z")
RULE_RE = re.compile(r"^[a-z0-9_]{1,40}\Z")
ROLE_RE = re.compile(r"^[A-Z][0-9]{1,2}\Z")
STATE_RE = re.compile(r"^[a-z_]{1,40}\Z")
COUNT = wl.integer(0, 100000)
REVIEW_NAME = wl.text(20)
PCT = wl.num(0, 100)
RET = wl.num(-100, 1000)
MAX_HORIZONS, MAX_ROWS, MAX_INDICES = 4, 40, 20


class ReviewShapeError(ValueError):
    """复盘产物里某一处形状不对：这一份整个 failed，不挑着写。"""


def _rv(v, check):
    """可空的字段：空原样；不空就要过 check，过不了整份作废。"""
    if v is None:
        return None
    r = check(v)
    if r is wl.DROP:
        raise ReviewShapeError
    return r


def _rv_need(v, check):
    if v is None:
        raise ReviewShapeError
    return _rv(v, check)


def _rv_obj(v) -> dict:
    if not isinstance(v, dict):
        raise ReviewShapeError
    return v


def _rv_list(v, cap: int) -> list:
    if not isinstance(v, list) or len(v) > cap:
        raise ReviewShapeError
    return v


def _rv_day(v):
    return _rv(v, lambda x: x if isinstance(x, str) and _DAY_ONLY.match(x) else wl.DROP)


def _rv_counts(raw: dict, min_n: int) -> dict:
    """计数和比率：比率只由计数算，n 不到门槛不给（只给计数）。"""
    n, hits = _rv_need(raw.get("n"), COUNT), _rv_need(raw.get("hits"), COUNT)
    if hits > n:
        raise ReviewShapeError
    rate = hits / n if n >= min_n and n > 0 else None
    return {"hits": hits, "n": n, "rate": rate}


def _rv_block(key: str, title: str, raw, min_n: int) -> dict:
    raw = _rv_obj(raw)
    st = raw.get("state")
    blank = {"key": key, "title": title, "hits": None, "n": None, "rate": None}
    if key == "diagnosis":
        if st != "personal":
            raise ReviewShapeError
        return blank | {"state": "personal", "reason": R_PERSONAL}
    if key == "premarket" and st == "missing":
        return blank | {"state": "missing", "reason": R_PREMARKET}
    if key == "formal" and st == "empty":
        return blank | {"state": "empty", "reason": R_FORMAL_EMPTY}
    if st != "counted":
        raise ReviewShapeError
    c = _rv_counts(raw, min_n)
    ok = c["rate"] is not None
    return {"key": key, "title": title, **c, "state": "ok" if ok else "insufficient",
            "reason": None if ok else f"样本 {c['n']}，门槛 {min_n}，只给计数"}


def _rv_suggestions(raw, min_n: int) -> dict:
    out = []
    for h in _rv_list(raw, MAX_HORIZONS):
        h = _rv_obj(h)
        row = {"horizon_td": _rv_need(h.get("horizon_td"), wl.integer(1, 250)), "decided": _rv_day(h.get("decided"))}
        if h.get("state") == "missing":
            out.append(row | {"state": "missing", "reason": R_CALENDAR, "blocks": []})
            continue
        if h.get("state") != "ok" or row["decided"] is None:
            raise ReviewShapeError
        blocks = _rv_obj(h.get("blocks"))
        out.append(row | {"state": "ok", "reason": None, "blocks": [_rv_block(k, t, blocks.get(k), min_n) for k, t in REVIEW_BLOCKS]})
    return {"note": REVIEW_NOTE, "min_n": min_n, "horizons": out}


def _rv_rows(raw: dict, min_n: int, key: str, check) -> list:
    rows = []
    for r in _rv_list(raw.get("rows"), MAX_ROWS):
        r = _rv_obj(r)
        rows.append({key: _rv_need(r.get(key), check), **_rv_counts(r, min_n)})
    return rows


def _rv_signals(raw, min_n: int) -> dict:
    raw = _rv_obj(raw)
    decided = _rv_day(raw.get("decided"))
    p = _rv_obj(raw.get("pillars"))
    if p.get("state") == "missing":
        pillars = {"state": "missing", "reason": f"缺失：{decided or '—'} 没有评分文件", "nearest_score_date": _rv_day(p.get("nearest_score_date")),
                   "rows": []}
    elif p.get("state") == "counted":
        rows = []
        for r in _rv_list(p.get("rows"), MAX_ROWS):
            r = _rv_obj(r)
            base_n = _rv(r.get("base_n"), COUNT)
            base = _rv(r.get("base_rate"), wl.num(0, 1))
            rows.append({"name": _rv_need(r.get("name"), REVIEW_NAME), **_rv_counts(r, min_n), "base_n": base_n,
                         "base_rate": base if base_n is not None and base_n >= min_n else None})
        pillars = {"state": "ok", "reason": None, "nearest_score_date": None, "rows": rows}
    else:
        raise ReviewShapeError
    parts = {}
    for name, key, check, why in (("rules", "rule", wl.text(40, RULE_RE), R_RULES), ("roles", "role", wl.text(3, ROLE_RE), R_ROLES)):
        x = _rv_obj(raw.get(name))
        if x.get("state") == "missing":
            parts[name] = {"state": "missing", "reason": why, "rows": []}
        elif x.get("state") == "counted":
            parts[name] = {"state": "ok", "reason": None, "rows": _rv_rows(x, min_n, key, check)}
        else:
            raise ReviewShapeError
    return {"decided": decided, "horizon_td": _rv(raw.get("horizon_td"), wl.integer(1, 250)), "min_n": min_n, "pillars": pillars, **parts}


def _rv_regime(raw) -> dict:
    raw = _rv_obj(raw)
    if raw.get("state") == "missing":
        return {"state": "missing", "code": None, "name": None, "days_in_state": None}
    if raw.get("state") != "ok":
        raise ReviewShapeError
    return {"state": "ok", "code": _rv_need(raw.get("code"), wl.text(40, STATE_RE)), "name": _rv(raw.get("name"), REVIEW_NAME),
            "days_in_state": _rv(raw.get("days_in_state"), COUNT)}


def _rv_market(raw, lookback: int) -> dict:
    raw = _rv_obj(raw)
    idx = []
    for x in _rv_list(raw.get("indices"), MAX_INDICES):
        x = _rv_obj(x)
        idx.append({"code": _rv_need(x.get("code"), wl.text(12, INDEX_CODE_RE)), "name": _rv_need(x.get("name"), REVIEW_NAME),
                    "close": _rv(x.get("close"), wl.num(0, 1000000)), "ret_1d": _rv(x.get("ret_1d"), RET), "ret_nd": _rv(x.get("ret_nd"), RET)})
    b, lm = _rv_obj(raw.get("breadth")), _rv_obj(raw.get("limits"))
    if b.get("state") == "ok":
        breadth = {"state": "ok", "reason": None, "n": _rv(b.get("n"), COUNT), "up_pct": _rv(b.get("up_pct"), PCT),
                   "above_ma20_pct": _rv(b.get("above_ma20_pct"), PCT), "above_ma60_pct": _rv(b.get("above_ma60_pct"), PCT),
                   "new_high_20d": _rv(b.get("new_high_20d"), COUNT), "new_low_20d": _rv(b.get("new_low_20d"), COUNT)}
    elif b.get("state") == "missing":
        breadth = {"state": "missing", "reason": R_DAILY, "n": None, "up_pct": None, "above_ma20_pct": None, "above_ma60_pct": None,
                   "new_high_20d": None, "new_low_20d": None}
    else:
        raise ReviewShapeError
    if lm.get("state") == "ok":
        limits = {"state": "ok", "reason": None, "limit_up": _rv(lm.get("limit_up"), COUNT), "limit_down": _rv(lm.get("limit_down"), COUNT),
                  "suspended": _rv(lm.get("suspended"), COUNT), "n": _rv(lm.get("n"), COUNT)}
    elif lm.get("state") == "missing":
        limits = {"state": "missing", "reason": R_DAILY, "limit_up": None, "limit_down": None, "suspended": None, "n": None}
    else:
        raise ReviewShapeError
    return {"lookback_td": lookback, "indices": idx, "breadth": breadth, "limits": limits, "regime": _rv_regime(raw.get("regime"))}


def _rv_watch(raw) -> dict:
    raw = _rv_obj(raw)
    return {"next_session": _rv_day(raw.get("next_session")), "window_end": _rv_day(raw.get("window_end")), "regime": _rv_regime(raw.get("regime")),
            "note": R_WATCH}


def review_data(raw, d: str) -> dict:
    """pr-1 → rv-1 的 data。只按预登记第 1 节点名取；多出来的键一律不出去；任何一处形状不对抛 ReviewShapeError。"""
    raw = _rv_obj(raw)
    if raw.get("format") != REVIEW_IN or raw.get("date") != d:
        raise ReviewShapeError
    th = _rv_obj(raw.get("thresholds"))
    min_s, min_h = _rv_need(th.get("suggestions"), wl.integer(1, 1000)), _rv_need(th.get("signals"), wl.integer(1, 1000))
    lookback = _rv_need(th.get("lookback_td"), wl.integer(1, 250))
    return {"format": REVIEW_OUT, "date": d, "suggestions": _rv_suggestions(raw.get("suggestions"), min_s),
            "signals": _rv_signals(raw.get("signals"), min_h), "market": _rv_market(raw.get("market"), lookback), "watch": _rv_watch(raw.get("watch"))}


def review_doc(ctx: Ctx) -> dict:
    """research/review.json（C14）。当天没有产物就是缺失，不拿更早一天的顶替；产物不对就整份 failed，异常类型名只进导出日志。"""
    p = ctx.paths.data_root / REVIEW_SUBDIR / f"{ctx.d}.json"
    if not p.is_file():
        return ctx.env("missing", SRC_REVIEW, reason=f"没有 {ctx.d} 的复盘产物：盘后复盘的公开部分这一天没有生成")
    try:
        data = review_data(src.read_json(p), ctx.d)
    except Exception as ex:  # noqa: BLE001  产物读坏了只影响这一份；只记类型名，只进导出日志
        ctx.export_errors.append("复盘 " + type(ex).__name__)
        return ctx.env("failed", SRC_REVIEW, reason=REVIEW_FAILED)
    return ctx.env("ok", SRC_REVIEW, data=data, labels=[REVIEW_LABEL])


# ---------------------------------------------------------------------------- 汇总
def _recordable(ctx: Ctx, deadline: str) -> dict:
    """现在还能不能记。这是写快照那一刻的判断；之后手机要自己拿 act_deadline 再比一次。"""
    if ctx.d < ctx.e:
        return {"can": False, "reason": f"这是 {ctx.d} 的内容，已经不是最新的决策日。现在记录会标为 late，不进主指标。"}
    t = parse_ts(deadline)
    if ctx.now >= t:
        return {"can": False, "reason": f"已过记录截止（{t.strftime('%m-%d')} 北京 {t.strftime('%H:%M')}）。现在记录会标为 late，不进主指标。"}
    return {"can": True, "reason": None}


def users_today(ctx: Ctx, research: dict) -> dict:
    """users/u01/today.json：站长对公开卡片的记录状态，加“不需要你做的”和空状态的原因。

    只来自主链（冻结事件和用户动作）和三棵共享树已有的材料。没有任何持仓内容：个人持仓的比例版不写在这里（见说明文件）。
    """
    if ctx.user is not None and not ctx.user["hash_ok"]:
        return ctx.env("failed", SRC_USER, reason="你自己的记录链校验没有通过，不显示记录状态")
    acts = my_actions(ctx)
    items: dict = {}
    no_action, empty = [], []
    for sec, name in CARD_SECTIONS.items():
        doc = research[name]
        if doc["status"] not in ("ok", "stale"):
            empty.append(f"{TITLES[sec]}：{doc['reason']}")
            continue
        data = doc["data"]
        ids = [c["item_id"] for c in data["cards"]]
        rec = _recordable(ctx, data["act_deadline"])
        if sec == "premarket":                    # 候选不放首页，不逐条决定
            no_action.append({"text": f"盘前候选 {len(ids)} 只，不需要逐条决定", "hint": "在研究页查看"})
            continue
        if not ids:
            cx = data["context"]
            if sec == "paper_orders":
                why = "今天不是调仓日" if cx.get("today_is_rebalance") is False else "今天没有纸面委托"
                nxt = f"，下一个调仓日 {cx['next_rebalance']}" if cx.get("next_rebalance") else ""
                no_action.append({"text": f"{why}，纸面账户没有委托{nxt}", "hint": None})
            else:
                no_action.append({"text": f"{TITLES[sec]}今天没有条目", "hint": None})
            continue                              # 空的合并卡不可记录（增补 W14.5），所以这里没有它
        for i in ids:
            items[i] = {"my_status": did_valid(i, acts), "recordable": rec}
        if sec in MERGED_CARD:
            each = [items[i]["my_status"] for i in ids]
            n_rec = sum(x != "未记录" for x in each)
            n_late = sum(x == "late" for x in each)
            # 四种状态（增补 W16.4，按 W18.4 第 2 条）：全都没有记录是未记录；全都有有效记录，一致取它、矛盾是冲突；
            # 全都只有 late 记录是 late；其余（有的有有效记录，有的只有 late 或没有）是“部分写入”，不显示成照做或不照做
            status = merged_did(ids, acts) if n_rec == 0 or n_late == 0 and n_rec == len(ids) or n_late == len(ids) else PARTIAL
            items[data["card_id"]] = {"my_status": status, "recordable": rec, "recorded_items": n_rec, "total_items": len(ids)}
    veto = research["veto_summary.json"]
    if veto["status"] in ("ok", "stale"):
        no_action.append({"text": f"否决命中 {veto['data']['n_items']} 条，已排除在候选之外", "hint": None})
    prod = production_state(ctx, ctx.d)
    det = ledger_checked(ctx, ctx.ledger_status)["detail"] if ctx.ledger_status is not None else {}   # 增补 H1：只用查过的值
    total = det.get("n_sections")
    frozen = (det.get("n_ok") or 0) if det.get("decision_date") == ctx.d else 0
    if not items:
        if prod["arrived_at"]:
            empty.append(f"产物 {parse_ts(prod['arrived_at']).strftime('%m-%d %H:%M')} 到齐（北京时间）")
        if total:
            empty.append(f"账本冻结 {frozen}/{total} 段")
    bad = prod if prod["status"] != "ok" else (production_state(ctx, ctx.e) if ctx.d < ctx.e else None)
    done = [x["date"] for x in ctx.events or [] if x["kind"] == "done"]
    failure = None
    if bad is not None and bad["status"] in ("failed", "unknown"):
        failure = {"raw": bad["reason"], "runbook": None, "last_success": max(done) if done else None}
    data = {"decision_date": ctx.d, "items": items, "personal_cards": [],
            "personal_note": "个人持仓不在这个文件里；比例版由另一个任务生成，本阶段还没有",
            "system": {"artifacts_ready_at": prod["arrived_at"], "late": bool(prod["arrived_at"]) and parse_ts(prod["arrived_at"]) >= ctx.visible,
                       "frozen_sections": frozen, "total_sections": total},
            "no_action": no_action, "empty_reasons": [] if items else empty, "failure": failure, "review": None}
    return ctx.env("ok", SRC_USER + "；夜间更新的完成标记", data=data,
                   notes=["recordable 是生成这份文件那一刻的判断；手机要拿卡片上的 act_deadline 再比一次"])


def my_actions(ctx: Ctx) -> dict:
    """站长的动作：主链里 W 之前写的，加上他自己链里的，按时间合并（增补 W1、W15.6）。"""
    main = ctx.chain["rows"] if ctx.chain.get("hash_ok") else []
    return us.merged_actions(main, [], ctx.user["rows"] if ctx.user else [])


def _timing(ctx: Ctx, r: dict) -> str:
    if r.get("late"):
        return "late"
    return "结果可见前" if parse_ts(r["recorded_at"]) < ctx.cal.result_visible_at(r["decision_date"]) else "结果可见后"


def users_decisions(ctx: Ctx) -> dict:
    """users/u01/decisions.json：最近 30 个交易日里站长的每条决定，按决策日分组。字段对齐客户端的 UsersDecisions。

    两种模式都读得出来：退路期间信心、证伪代码、回执在网关日志里，用动作的 seq 对上；用户链启用后它们就在链上。
    个人持仓的行本阶段记不了，所以这里没有它们。二乘二表（增补 W6）还没有实现，summary 恒为空，不给 0。
    """
    ch = ctx.chain
    if not ch.get("exists"):
        return ctx.env("missing", SRC_USER, reason="还没有决策账本")
    if not ch["hash_ok"] or verify_failed(ctx):
        return ctx.env("failed", SRC_USER, reason="决策账本的校验没有通过，不从它列出决定")
    if ctx.user is not None and not ctx.user["hash_ok"]:
        return ctx.env("failed", SRC_USER, reason="你自己的记录链校验没有通过，不从它列出决定")
    acts = my_actions(ctx)
    user_rows = ctx.user["rows"] if ctx.user else []
    seen_w = {(r.get("ref"), r.get("item_id")) for r in user_rows if r.get("kind") == "seen"}
    gw_log = [r for r in src.read_jsonl(ctx.paths.gw_state / "actions.jsonl") if r.get("uid") == us.OWNER]
    gw_acts = {r.get("seq"): r for r in gw_log if r.get("t", "done") == "done" and r.get("seq") is not None}
    want, got = {}, {}
    for r in gw_log:                                   # 退路：登记了 n 条、写成的不足 n 条的幂等编号（增补 W16.3）
        if r.get("t") in ("intent", "done") and isinstance(r.get("n"), int):
            want[r.get("idem")] = r["n"]
        if r.get("t") == "done":
            got.setdefault(r.get("idem"), set()).add(r.get("i"))
    state = us.batch_state(user_rows)                  # 用户链：没有作废的不完整的批；已经作废的批
    incomplete = sum(len(got.get(k, ())) < n for k, n in want.items()) + sum(not x["complete"] and x["void"] is None and bool(x["rows"]) for x in state.values())
    voided = [x for x in state.values() if x["void"] is not None]
    days = ctx.cal.days
    i = ctx.cal.index(ctx.d)
    window = set(days[max(0, i - DECISION_DAYS + 1):i + 1])
    out = []
    by_day: dict = {}
    for r in ch["rows"]:
        if r.get("kind") == "freeze" and r.get("status") == "ok" and r.get("decision_date") in window and r.get("section") in DECISION_SECTIONS:
            by_day.setdefault(r["decision_date"], []).append(r)
    for d in sorted(by_day, reverse=True):
        deadline = close_of(ctx.cal.next_session(d))
        visible = ctx.cal.result_visible_at(d)
        row = {"decision_date": d, "pending": 0, "recorded": 0, "before_visible": 0, "late": 0, "items": []}
        for ev in by_day[d]:
            ref = ev["hash"][:16]
            for it in ev.get("items") or []:
                recs = acts.get(it["item_id"]) or []
                if not recs:
                    row["pending"] += ctx.now < deadline          # 过了截止还没记的不再算待决定
                    continue
                ok = [x for x in recs if not x.get("late")]
                r = (ok or recs)[-1]                               # 截止前的最后一条；只有截止后的就取最后一条，标 late
                row["recorded"] += 1
                row["late"] += not ok
                row["before_visible"] += bool(ok) and parse_ts(r["recorded_at"]) < visible
                extra = r if "view_ref" in r else (gw_acts.get(r["seq"]) or {})        # 用户链的事件自己带着；主链的去网关日志里找
                if extra.get("hash") not in (None, r["hash"]):
                    extra = {}                                     # seq 对上了但不是同一条：不认
                vref = (extra.get("view_ref") or {}).get("ref")
                has_seen = extra.get("seen_seq") is not None or extra.get("seen_rid") is not None or (vref, it["item_id"]) in seen_w
                seen = "没有看到回执" if not has_seen else "看到了当前冻结版" if vref == ref else "看到的是旧版"
                pub = wl.keep({k: it.get(k) for k in wl.CARD}, wl.CARD, [], "x")
                code = stock_code(pub["ticker"])                                            # 过不了代码检查的当作没有代码（事后改动 28.1）
                title = decision_title(pub["name"], code, pub["action"])                    # 名称（代码.后缀） · 动作（裁决 D9）
                row["items"].append({"item_id": it["item_id"], "title": title, "ticker": code, "name": pub["name"],
                                     "section": ev["section"], "did": r["did"], "fraction": r.get("fraction"),
                                     "timing": _timing(ctx, r), "seen": seen, "falsify_code": extra.get("falsify_code"),
                                     "confidence": extra.get("confidence"), "seq": r["seq"], "hash": r["hash"][:10], "scorable": True,
                                     "chain": "用户链" if "view_ref" in r else "主链"})
        if row["pending"] or row["recorded"] or any(ev.get("items") for ev in by_day[d]):
            out.append(row)
    data = {"days": out, "summary": None, "summary_note": "过程与结果的二乘二表还没有实现，这里不给数，也不给 0",
            "window": {"from": min(window), "to": ctx.d, "trading_days": DECISION_DAYS},
            "incomplete_batches": incomplete, "voided_batches": {"n": len(voided), "n_actions": sum(len(x["rows"]) for x in voided)},
            "mode": "用户链" if ctx.user is not None else "主链加网关日志"}
    return ctx.env("ok", SRC_USER + "；网关日志里的回执和信心", data=data,
                   notes=["退路期间的回执记在网关日志里，不是哈希链"] if ctx.user is None else [])


def build_trees(ctx: Ctx) -> tuple[dict, list[dict]]:
    """返回 ({树: {相对路径: 文件}}, 被隐私闸拦下的清单)。图表序列出错的清单放在 ctx.chart_errors（只给导出日志）。"""
    research = {name: section_doc(ctx, sec) for sec, name in CARD_SECTIONS.items()} | {"veto_summary.json": veto_doc(ctx)}
    raw = {"judge": {"status.json": judge_status(ctx), "calendar.json": judge_calendar(ctx), "regime.json": judge_regime(ctx),
                     "paper_summary.json": judge_paper(ctx), "scoreboard.json": scoreboard(ctx), "reconcile_system.json": reconcile_system(ctx),
                     "experiments.json": experiments_doc(ctx), "arena.json": arena_doc(ctx)},
           "research": research | stock_docs(ctx, research) | {"review.json": review_doc(ctx)},
           "ops": {"health.json": health(ctx), "ledger.json": ledger_doc(ctx)},          # ledger 在 research 之后生成：要带上白名单丢了什么
           "users/u01": {"today.json": users_today(ctx, research), "decisions.json": users_decisions(ctx)}}
    # 图表用的序列（S1）：只往已有文件里加可选字段；出错不影响宿主文件。出错清单只给导出日志（增补 D1）
    from quantmind.v2.mobile_export import series

    ctx.chart_errors = list(series.attach(ctx, raw) or [])
    ctx.export_errors = series._capped(ctx.export_errors)
    trees: dict = {}
    blocked = []
    for t, docs in raw.items():
        trees[t] = {}
        for rel, doc in docs.items():
            trees[t][rel], hit = gate(doc)
            if hit:
                blocked.append({"tree": t, "path": rel, "where": hit})
    return trees, blocked
