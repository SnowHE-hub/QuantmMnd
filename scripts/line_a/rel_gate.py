"""scripts/line_a/rel_gate.py — 每日运行的分级判定（"决策日不缺席"）.

只读检查点、compact 清单、status，不调任何接口，只用标准库（在 cron 环境里启动快，不依赖 pandas）。写的文件只有
--out / --log-dir 指定的那几个，都在日志目录。分级依据写在下面两张表里；判定规则：

  关键（critical）  失败就停，当天 FAILED。
  覆盖（coverage）  只有 END 那个分块成功、失败分块都留有旧分片时才算陈旧，否则同关键（F0 闸门要求 END 当天的行）。
  V2 暂缓（hold_v2）线 A 只是旧，V2 否决会算错：线 A 照常走完，status 写 CORE DONE，V2 这一天不开工，事后补算。
  陈旧（stale）     继续跑，下游用已有数据，写清陈旧到哪一天。

"陈旧到哪一天" = 该接口最后一次全部分块成功的 END（<api>_<END>.manifest.json 里 failed_or_truncated 为空的最新一份，
不含本次 END）。陈旧天数超过 MAX_LAG_TD 个交易日的接口升级为关键，理由见 MAX_LAG_TD 的注释。

子命令（退出码 0 = 可以继续，3 = 关键失败，2 = 参数或文件错误）：
  events  事件步骤 rc=2 之后判定各接口；--out 写当天的陈旧清单
  step    某个生产步骤失败时，新规则会怎么处理（影子模式记录用）
  core    账本之后判定 ALL DONE / CORE DONE 怎么写、研究跑不跑
  qsince  财报三队列的触发窗口起点和全市场对账窗口起点（两者分开，见 queues_since）
  release 把已经补齐的 HELD 日子放行给 V2（见 held_days）
  result  当天的最终判定：full / partial / core_only / failed；写 freshness 给健康检查看
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

TERMINAL_OK = ("done", "empty")
CRITICAL, COVERAGE, HOLD_V2, STALE = "critical", "coverage", "hold_v2", "stale"

# build_daily_events 的 moneyflow 滚动窗口是 rolling(20, min_periods=15)：线 A 缺 6 天以上特征变成空值（全截面），
# 那就是算错不是旧。留到 5 个交易日：再久要人看，不能让一个坏掉的接口悄悄漂下去。
MAX_LAG_TD = 5
# V2 的 s_mf_main_5d 分子缺日、分母（日线成交额）不缺：陈旧 1、2 天缩小 20%、40%，3 天起全截面变空。线 A 还是旧，V2 从这里起暂缓。
MONEYFLOW_HOLD_LAG = 3

# 16 个事件接口。核对过的下游：冻结构建器 build_daily_events（只用 < as_of 的行）、F0 snapshot、F1、event_monitor（旁路）、
# fin_queue（财报触发）、F6 证据、challengers.c5_flags、V2 pillars（否决 "" = 已核查未命中）。
API_TIERS: dict[str, tuple[str, str]] = {
    "stk_limit": (COVERAGE, "F0 关键表：END 没有行则 data_ready=False，day 被跳过；F1 涨跌停标记；limit_up_cnt_20d 缺日按未涨停计"),
    "suspend_d": (COVERAGE, "F0 关键表：同上；F1 停牌标记决定买卖执行风险"),
    "namechange": (CRITICAL, "ST/退市是当前状态不是历史信息：c5 挑战臂按它排除 ST，F1 按它限制新买，V2 veto_st 会把新 ST 记成已核查未命中"),
    "stk_holdertrade": (HOLD_V2, "线 A 只影响 insider_net_ratio_90d（<as_of，旧）；V2 veto_holder_reduction 会把漏掉的减持记成已核查未命中"),
    "share_float": (HOLD_V2, "线 A 只影响 unlock_ratio_next60（旧）；V2 veto_unlock 同上"),
    "forecast": (STALE, "fc_* 特征取 <as_of 最近一条（旧）；是财报触发源，qsince 补回窗口"),
    "express": (STALE, "express_np_growth 同上；是财报触发源，qsince 补回窗口"),
    "disclosure_date": (STALE, "只作财报触发源和证据，qsince 补回窗口"),
    "stk_holdernumber": (STALE, "holder_num_chg 取 <as_of 最近一条，180 天有效（旧）；V2 同口径"),
    "repurchase": (STALE, "repurchase_flag_90d 与 V2 回购特征只影响有新公告的股票（旧）"),
    "moneyflow": (STALE, "线 A 滚动 20 日比值缺日不进分子分母（旧），上限见 MAX_LAG_TD；V2 分子缺日分母不缺，见 MONEYFLOW_HOLD_LAG"),
    "top_list": (STALE, "线 A 只进旁路；V2 未上榜日记 0，缺日少计（旧）"),
    "top_inst": (STALE, "inst_net_buy_20d 缺日按 0，只影响上榜股票（旧）"),
    "block_trade": (STALE, "block_discount_20d 缺日按 0，只影响有大宗的股票（旧）"),
    "index_weight": (STALE, "每日路径里只有 snapshot 记水位，没有计算读它"),
    "pledge_stat": (STALE, "周度统计，线 A 只作 F6 证据；V2 e_pledge_ratio 35 天内有效（旧）"),
}
# 财报三队列的触发源：窗口 (LAST, END] 外的触发事件不会再被看到，所以陈旧时必须把窗口往前挪（qsince）。
FIN_TRIGGERS = ("disclosure_date", "forecast", "express")
# F6 的证据表（A1_EVENTS、A3_EVENTS）：陈旧时 F6 会在缺证据的情况下写结论，当天不跑，数据补齐后 _changed 会重新触发。
F6_EVIDENCE = ("forecast", "express", "stk_holdertrade", "share_float", "repurchase", "pledge_stat")

# 生产步骤。day_* 算 day。hard = 失败即 FAILED；soft = 陈旧继续；tail = ALL DONE 之后，失败记 partial。
STEP_TIERS: dict[str, tuple[str, str]] = {
    "lake": ("hard", "行情序列（daily、adj_factor、daily_basic 是 F0 关键表）"),
    "events": ("gate", "按 API_TIERS 逐个接口判定"),
    "events_cmp": ("hard", "全部 <api>_<END> 必须写出：缺文件时 make_fwd_root 静默退回 20261009 冻结版，特征用到 4 周前的数据，是错不是旧"),
    "stock_basic": ("hard", "sb_merge 要读 stock_basic_full_<END>，make_fwd_root 要链接合并结果，缺了后面全停"),
    "fin_queues": ("soft", "财报表只追加、原子写，失败只是旧；下次窗口从上次成功起（qsince），不丢触发"),
    "index_extra": ("soft_hold_v2", "线 A 只给 M 层和账户基准；V2 regime 读 000852、932000，陈旧当天写出带空值的 regime_D，第二天前缀比对失败，态势链一直停住"),
    "cninfo": ("soft_hold_v2", "线 A 只进旁路和 F6；V2 公告否决缺分区时不会记空值，当天 V2 暂缓"),
    "report_rc": ("soft", "只给 F6 A4"),
    "snapshot": ("hard", "F0 闸门：data_ready=False 时 day 退出码是 0 但没有评分"),
    "prices": ("hard", "价格面板"),
    "sb_merge": ("hard", "影子数据根的输入"),
    "qlib_dump": ("hard", "Alpha158 的输入"),
    "fwd_root": ("hard", "影子数据根"),
    "builders": ("hard", "评分的特征"),
    "day": ("hard", "评分"),
    "books": ("hard", "账本"),
    "research": ("tail", "影子研究，不改账本"),
    "formal": ("tail_key", "正式日报：在 ALL DONE 之后，失败时 V2 已开工，只能记 partial 并在健康检查标明"),
    "ledger": ("tail_key", "模拟账户账本：同上"),
    "research_claude": ("tail", "U23 临时研究"),
    "brain_claude": ("tail", "U23 临时大脑"),
}
SOFT_DATA_STEPS = ("fin_queues", "index_extra", "cninfo", "report_rc")
TAIL_KEY = ("formal", "ledger")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LINE = re.compile(r"^(?P<n>[A-Za-z0-9_.\-]+) (?P<what>start|exit|skip|stale)\b ?(?P<rest>.*)$")


def ymd(iso: str) -> str:
    return iso.replace("-", "")


def iso(tag: str) -> str:
    return f"{tag[:4]}-{tag[4:6]}-{tag[6:8]}"


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def write_atomic(p: Path, text: str) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


# ---------------------------------------------------------------- 检查点与清单
def bad_chunks(events_dir: Path, api: str) -> dict[str, dict]:
    p = events_dir / "_checkpoints" / f"{api}.json"
    if not p.exists():
        return {}
    return {k: v for k, v in _load(p).get("chunks", {}).items() if v.get("state") not in TERMINAL_OK}


def last_clean_end(events_dir: Path, api: str, end: str) -> str | None:
    """本次 END 之前，该接口最后一次全部分块成功的 END（ISO）；一份也没有时返回 None。"""
    for f in sorted(events_dir.glob(f"{api}_2*.manifest.json"), reverse=True):
        tag = f.name[len(api) + 1:].split(".")[0]
        if not re.fullmatch(r"\d{8}", tag) or iso(tag) >= end:
            continue
        try:
            if not _load(f).get("failed_or_truncated"):
                return iso(tag)
        except (OSError, ValueError):
            continue
    return None


def trade_days(events_dir: Path) -> list[str]:
    """交易日（ISO）：stk_limit 按交易日分块，检查点的键就是日历，不用读 parquet。"""
    p = events_dir / "_checkpoints" / "stk_limit.json"
    if not p.exists():
        return []
    return sorted(iso(k) for k in _load(p).get("chunks", {}) if re.fullmatch(r"\d{8}", k))


def lag_td(days: list[str], through: str | None, end: str) -> int | None:
    if through is None or not days:
        return None
    return sum(1 for d in days if through < d <= end)


def end_chunk_ok(events_dir: Path, api: str, end: str) -> bool:
    """END 那个分块是终态成功，且所有失败分块都留有旧分片（failed 不会删旧文件）。"""
    key = ymd(end) if api == "stk_limit" else ymd(end)[:6]
    bad = bad_chunks(events_dir, api)
    return key not in bad and all((events_dir / "_parts" / api / f"{k}.parquet").exists() for k in bad)


def classify_events(events_dir: Path, apis: list[str], end: str) -> dict:
    """逐个接口判定。decision = ok（没有失败分块）/ stale（可继续）/ critical（必须停）。"""
    days = trade_days(events_dir)
    out: dict = {"end": end, "apis": {}, "critical": [], "hold_v2": False, "skip_research": False}
    for api in apis:
        bad = bad_chunks(events_dir, api)
        if not bad:
            continue
        tier, why = API_TIERS.get(api, (CRITICAL, "不在分级表里的接口按关键处理"))
        through = last_clean_end(events_dir, api, end)
        lag = lag_td(days, through, end)
        errors = sorted({str(v.get("error", v.get("state")))[:120] for v in bad.values()})[:3]
        rec = {"tier": tier, "stale_through": through, "lag_td": lag, "bad_chunks": sorted(bad)[:20], "n_bad": len(bad),
               "errors": errors, "why": why}
        if tier == CRITICAL:
            out["critical"].append(f"{api}: {why}")
        elif tier == COVERAGE and not end_chunk_ok(events_dir, api, end):
            out["critical"].append(f"{api}: END 分块缺失或没有旧分片（{why}）")
        elif lag is None or lag > MAX_LAG_TD:
            out["critical"].append(f"{api}: 已陈旧 {lag if lag is not None else '未知'} 个交易日，超过上限 {MAX_LAG_TD}")
        else:
            out["hold_v2"] = out["hold_v2"] or tier == HOLD_V2 or (api == "moneyflow" and lag >= MONEYFLOW_HOLD_LAG)
            out["skip_research"] = out["skip_research"] or api in F6_EVIDENCE
        out["apis"][api] = rec
    out["decision"] = "critical" if out["critical"] else ("stale" if out["apis"] else "ok")
    return out


def stale_items(doc: dict | None) -> list[str]:
    return [f"{k}@{v.get('stale_through')}" for k, v in sorted(((doc or {}).get("apis") or {}).items())]


# ---------------------------------------------------------------- status
def parse_status(text: str) -> dict:
    """status 的结构化视图。同一步多次运行取最后一次；skip (done) 不改变已有结果。"""
    steps: dict[str, dict] = {}
    st = {"steps": steps, "all_done": False, "core_done": False, "stop": None, "research_skip": None, "core_note": "", "manual": []}
    for ln in text.splitlines():
        if ln.startswith("ALL DONE"):
            st["all_done"] = True
        elif ln.startswith("CORE DONE"):
            st["core_done"] = True
            st["core_note"] = ln.split("HOLD_V2", 1)[1] if "HOLD_V2" in ln else ""
        elif ln.startswith("manual "):
            st["manual"].append(ln.split()[1])
        elif ln.startswith("STOP at "):
            st["stop"] = ln[8:].strip()
        elif ln.startswith("research skipped:"):
            st["research_skip"] = ln[len("research skipped:"):].strip()
        m = LINE.match(ln)
        if not m:
            continue
        s = steps.setdefault(m["n"], {"state": None, "rc": None})
        if m["what"] == "start":
            s.update(state="running", rc=None)
        elif m["what"] == "exit":
            s.update(state="exit", rc=int(m["rest"].split()[0]))
        elif m["what"] == "stale":
            s.update(state="stale", rc=int(re.search(r"rc=(\d+)", m["rest"]).group(1)) if "rc=" in m["rest"] else None)
        elif s["state"] is None:
            s.update(state="exit", rc=0)
    return st


def _step_problem(s: dict | None) -> str | None:
    if s is None:
        return "missing"
    if s["state"] == "running":
        return "no-exit"
    if s["state"] == "exit" and s["rc"] != 0:
        return f"rc={s['rc']}"
    return None


def data_problems(steps: dict, doc: dict | None, data_steps: tuple[str, ...] = SOFT_DATA_STEPS) -> tuple[list[str], bool]:
    """陈旧的接口和失败的软数据步骤：返回 (明细, V2 是否要暂缓)。ALL DONE 怎么写和最终判定都走这里。"""
    items = [f"stale={x}" for x in stale_items(doc)]
    hold = bool(doc and doc.get("hold_v2"))
    for n in data_steps:
        if p := _step_problem(steps.get(n)):
            items.append(f"soft={n}:{p}")
            hold = hold or STEP_TIERS[n][0] == "soft_hold_v2"
    return items, hold


def evaluate(status_text: str, stale_doc: dict | None, *, tail: tuple[str, ...] = ("research", "formal", "ledger"),
             data_steps: tuple[str, ...] = SOFT_DATA_STEPS) -> dict:
    """当天的最终判定。tail / data_steps 是这一天应该有的步骤（回放历史时按当时的脚本传入）。"""
    st = parse_status(status_text)
    steps = st["steps"]
    if not (st["all_done"] or st["core_done"]):
        return {"kind": "failed", "stop": st["stop"], "detail": f"stop={st['stop'] or 'unfinished'}", "items": [], "hold_v2": False}
    items, hold = data_problems(steps, stale_doc, data_steps)
    hold = hold or st["core_done"]
    items = [f"hold={x}" for x in ("release-failed", "gate-error") if x in st["core_note"]] + items
    items += [f"manual={d}" for d in sorted(set(st["manual"]))]
    notes = []
    for n in tail:
        if n == "research" and st["research_skip"] is not None:
            notes.append(f"research skipped: {st['research_skip']}")
            continue
        if p := _step_problem(steps.get(n)):
            items.append(f"{'KEY' if n in TAIL_KEY else 'tail'}={n}:{p}")
    for n in ("research_claude", "brain_claude"):
        if p := (n in steps and _step_problem(steps[n])):
            items.append(f"tail={n}:{p}")
    kind = "core_only" if st["core_done"] else ("partial" if items else "full")
    return {"kind": kind, "items": items, "notes": notes, "hold_v2": hold, "detail": " ".join(items)}


# ---------------------------------------------------------------- 子命令
def cmd_events(a) -> int:
    doc = classify_events(Path(a.events_dir), a.apis.split(","), a.end)
    if a.rc not in (0, 2):
        doc["critical"].append(f"events rc={a.rc}：不是分块失败（rc=2），不能确认各接口都跑过")
        doc["decision"] = "critical"
    if a.out and doc["decision"] != "critical":
        write_atomic(Path(a.out), json.dumps(doc, ensure_ascii=False, indent=1))
    print(f"decision={doc['decision']} apis={','.join(stale_items(doc)) or '-'} hold_v2={int(doc['hold_v2'])} "
          f"skip_research={int(doc['skip_research'])}" + "".join(f"; {c}" for c in doc["critical"][:4]))
    return 3 if doc["decision"] == "critical" else 0


def cmd_step(a) -> int:
    name = "day" if a.name.startswith("day_") else a.name
    tier, why = STEP_TIERS.get(name, ("hard", "不在分级表里的步骤按关键处理"))
    print(f"step={a.name} rc={a.rc} tier={tier} would={'stop' if tier == 'hard' else 'continue'} ({why})")
    return 0


def _doc(path: str | None) -> dict | None:
    p = Path(path) if path else None
    return _load(p) if p and p.exists() else None


def cmd_core(a) -> int:
    doc = _doc(a.stale_json)
    items, hold = data_problems(parse_status(Path(a.status).read_text(encoding="utf-8", errors="replace"))["steps"], doc)
    kind = "hold" if hold else ("partial" if items else "all")
    print(f"{kind}\t{int(bool(doc and doc.get('skip_research')))}\t{' '.join(items)}")
    return 0


def last_fin_ok(log_dir: Path, end: str) -> str | None:
    """本次 END 之前，财报三队列最后一次成功的 END。"""
    for d in sorted(log_dir.glob("[0-9]" * 8), reverse=True):
        if iso(d.name) >= end:
            continue
        st = d / "status"
        if st.exists() and re.search(r"^fin_queues exit 0", st.read_text(encoding="utf-8", errors="replace"), re.M):
            return iso(d.name)
    return None


def queues_since(events_dir: Path, log_dir: Path, end: str, last: str) -> tuple[str, str]:
    """返回 (触发窗口起点, 对账窗口起点)。
    触发窗口 = LAST、触发接口最后一次全部成功的 END、三队列最后一次成功的 END，三者取最早。
    对账窗口只看 LAST 和三队列最后成功日：触发源陈旧不等于对账没做，把窗口前移跨过截止日次日会白做一次全市场对账（约 8 小时）。"""
    fin = [last, last_fin_ok(log_dir, end)]
    trig = [last_clean_end(events_dir, api, end) for api in FIN_TRIGGERS]
    return min(c for c in (*fin, *trig) if c), min(c for c in fin if c)


def cmd_qsince(a) -> int:
    print(*queues_since(Path(a.events_dir), Path(a.log_dir), a.end, a.last))
    return 0


def held_days(log_dir: Path, end: str) -> list[str]:
    """本次 END 之前写了 CORE DONE、还没放行的日子（ISO，升序）。"""
    out = []
    for d in sorted(log_dir.glob("[0-9]" * 8)):
        st = d / "status"
        if iso(d.name) >= end or not st.exists():
            continue
        p = parse_status(st.read_text(encoding="utf-8", errors="replace"))
        if p["core_done"] and not p["all_done"]:
            out.append(iso(d.name))
    return out


def cmd_release(a) -> int:
    """这一次运行 V2 否决用的数据都干净：更早的 HELD 日子的数据已经补齐，在它的 status 里补 ALL DONE，V2 下一次缺口补齐按日期顺序
    先建它（特征、评分、regime_D 都建，as_of 过滤保证不看后面的数据）。必须在本次 END 写 ALL DONE 之前做：否则 V2 会把 HELD 日子记成
    not_done 跳过，建完 END 之后这一天就不再被提起（daily_v2 只看最大已建日期）。
    例外：cninfo 只重抓最近 4 天，更早的 HELD 日子公告没补，留给人（见 docs/line_a/reliability.md）：输出 manual <D>，写进 cron.log；
    脚本把这行输出写进 END 的 status，RESULT 和 freshness 由 evaluate 带上。每次非暂缓运行都提醒，直到人处理。
    任何异常都以非 0 退出：调用方看到失败时不写 ALL DONE。"""
    log_dir = Path(a.log_dir)
    now = a.now or time.strftime("%F %T")
    for d in held_days(log_dir, a.end):
        st = log_dir / ymd(d) / "status"
        if d < a.cn0 and "soft=cninfo:" in st.read_text(encoding="utf-8", errors="replace"):
            with (log_dir / "cron.log").open("a", encoding="utf-8") as f:
                f.write(f"{now} MANUAL {d} HELD day needs a cninfo backfill by hand, see docs/line_a/reliability.md\n")
            print(f"manual {d}")
            continue
        with st.open("a", encoding="utf-8") as f:
            f.write(f"ALL DONE {now} RELEASED by {a.end}\n")
        with (log_dir / "cron.log").open("a", encoding="utf-8") as f:
            f.write(f"{now} RELEASED {d} for V2 by the clean run of {a.end}\n")
        print(f"released {d}")
    return 0


def cmd_result(a) -> int:
    status = Path(a.status)
    text = status.read_text(encoding="utf-8", errors="replace") if status.exists() else ""
    r = evaluate(text, _doc(a.stale_json))
    line = f"{a.end} {r['kind']} {r['detail']}".strip()
    if not a.dry:
        write_atomic(Path(a.log_dir) / "freshness", line + "\n")
    print(f"{r['kind']}\t{r['detail']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("events")
    p.add_argument("--events-dir", required=True)
    p.add_argument("--apis", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--rc", type=int, required=True)
    p.add_argument("--out")
    p.set_defaults(fn=cmd_events)
    p = sub.add_parser("step")
    p.add_argument("--name", required=True)
    p.add_argument("--rc", type=int, required=True)
    p.set_defaults(fn=cmd_step)
    p = sub.add_parser("core")
    p.add_argument("--status", required=True)
    p.add_argument("--stale-json")
    p.set_defaults(fn=cmd_core)
    p = sub.add_parser("qsince")
    p.add_argument("--events-dir", required=True)
    p.add_argument("--log-dir", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--last", required=True)
    p.set_defaults(fn=cmd_qsince)
    p = sub.add_parser("release")
    p.add_argument("--log-dir", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--cn0", required=True, help="本次巨潮重抓的起点")
    p.add_argument("--now")
    p.set_defaults(fn=cmd_release)
    p = sub.add_parser("result")
    p.add_argument("--status", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--log-dir", required=True)
    p.add_argument("--stale-json")
    p.add_argument("--dry", action="store_true")
    p.set_defaults(fn=cmd_result)
    a = ap.parse_args(argv)
    for k in ("end", "last"):
        if getattr(a, k, None) is not None and not DATE_RE.match(getattr(a, k)):
            print(f"bad {k}: {getattr(a, k)!r}", file=sys.stderr)
            return 2
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
