"""quantmind.v2.exits.events — 事件来源（按时点，只读）：数据湖事件快照 + 巨潮公告标题 + 每日运行的旁路重大事件 + Agent 大脑标记.

EventSource.scan(代码列表, as_of, 起, 解禁窗口终点) → ({代码: [EventItem]}, {来源: "ok" 或缺失原因})
- fina_audit（审计意见）、forecast（业绩预告）、express（业绩快报）、stk_holdertrade（股东增减持）、namechange（简称变更）：
  数据湖 events/<表>_<日期>.parquet 的最新一份，公告日在 [起, as_of]（按代码过滤、只读需要的列）；
- share_float（解禁）：公告日 ≤ as_of、解禁日在 (as_of, 终点] 的合计比例（与 event_monitor 的 E13 同口径，窗口按交易日）；
- 巨潮公告：text/cninfo/_parts/<自然日>.parquet，发布日在 [起, as_of]，标题用 quantmind.line_a.evidence.ann_types 的规则分类
  （每日旁路对 14 类另用 MacBERT；这里统一用规则，历史日期也能复现）；
- 旁路：窗口内每个有每日运行的日子的 bypass（api_analytics.day_outputs(d)['bypass']），只补充上面没覆盖到的证据编号；
- 大脑：research/daily/<d>/brain_memo.json 的 flags（公开数据推理，不含个人持仓）。**现在只读主根 data/line_a_v2**：
  Claude 临时大脑（Haiku，序列 T-056-H）的根 data/line_a_v2_claude 由开关 READ_CLAUDE_BRAIN 控制，默认关
  （docs/v2/prereg/D1_decision_ledger.md 事后改动 17.7：usage 复核通过、站长知情之前，Haiku 标记不能改变诊断动作）。
  打开后的读法见 quantmind.v2.research_root（先主根，后 Claude 根，只对 2026-11-11 及以后的运行日），来自 Claude 根的事件 attrs 带 root。
证据编号沿用 event_monitor 的格式：tushare:<表>:<主键…>、cninfo:ann:<id>；旁路 bypass:<日>:<代码>；大脑 brain:<日>:<代码>。
缺失的来源在返回的 sources 里写明原因，不当作"没有事件"。
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from quantmind.v2.exits.schema import EventItem
from quantmind.v2.research_root import claude_root, memo_usable, pick

ROOT = Path("/home/lenovo/projects/quantmind")
LAKE = ROOT / "data/lake"
OUT = ROOT / "data/line_a_v2"
READ_CLAUDE_BRAIN = False           # 大脑事件读不读 Claude 根。打开只改这一处；打开之前先在 D1 预登记里记一条事后改动（17.7）


def _ymd(d) -> str:
    return pd.Timestamp(d).strftime("%Y%m%d")


def _iso(s) -> str:
    s = str(s).replace("-", "")[:8]
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


class EventSource:
    def __init__(self, lake: Path = LAKE, out: Path = OUT, *, run_dates: list | None = None, claude_out: Path | None = None):
        self.lake, self.out = Path(lake), Path(out)
        self.claude_out = Path(claude_out) if claude_out is not None else claude_root(self.out)   # 默认 out 同级的 <名字>_claude
        if run_dates is None:
            from quantmind.v2.exits.providers import run_dates as _rd
            run_dates = _rd(self.out)
        self.runs = list(run_dates)

    def _latest(self, api: str) -> Path | None:
        fs = sorted((self.lake / "events").glob(f"{api}_2*.parquet"))
        return fs[-1] if fs else None

    def _read(self, api: str, cols: list[str], tickers: list[str], lo: str, hi: str, col: str = "ann_date") -> pd.DataFrame | None:
        p = self._latest(api)
        if p is None:
            return None
        x = pd.read_parquet(p, columns=cols, filters=[("ts_code", "in", tickers), (col, ">=", lo), (col, "<=", hi)])
        x.attrs["file"] = p.name
        return x

    def scan(self, tickers, as_of, start, unlock_end) -> tuple[dict[str, list[EventItem]], dict[str, str]]:
        tk = sorted(set(tickers))
        d = pd.Timestamp(as_of).normalize()
        lo, hi = _ymd(start), _ymd(d)
        ev: dict[str, list[EventItem]] = {t: [] for t in tk}
        src: dict[str, str] = {}
        if not tk:
            return ev, src

        def add(e: EventItem) -> None:
            ev.setdefault(e.ticker, []).append(e)

        x = self._read("fina_audit", ["ts_code", "ann_date", "end_date", "audit_result"], tk, lo, hi)
        src["fina_audit"] = "ok" if x is not None else "missing: 没有 fina_audit 快照"
        for r in (x.itertuples() if x is not None else ()):
            add(EventItem(r.ts_code, _iso(r.ann_date), "fina_audit", "audit",
                          f"tushare:fina_audit:{r.ts_code}:{r.end_date}:{r.ann_date}", f"审计意见：{r.audit_result}",
                          {"audit_result": r.audit_result, "end_date": r.end_date}))
        x = self._read("forecast", ["ts_code", "ann_date", "end_date", "type", "p_change_min", "p_change_max"], tk, lo, hi)
        src["forecast"] = "ok" if x is not None else "missing: 没有 forecast 快照"
        for r in (x.itertuples() if x is not None else ()):
            add(EventItem(r.ts_code, _iso(r.ann_date), "forecast", "forecast",
                          f"tushare:forecast:{r.ts_code}:{r.end_date}:{r.ann_date}",
                          f"业绩预告 {r.type}，变动 {r.p_change_min}～{r.p_change_max}%",
                          {"type": r.type, "p_change_min": r.p_change_min, "p_change_max": r.p_change_max}))
        x = self._read("express", ["ts_code", "ann_date", "end_date", "yoy_net_profit"], tk, lo, hi)
        src["express"] = "ok" if x is not None else "missing: 没有 express 快照"
        for r in (x.itertuples() if x is not None else ()):
            add(EventItem(r.ts_code, _iso(r.ann_date), "express", "express",
                          f"tushare:express:{r.ts_code}:{r.end_date}:{r.ann_date}", f"业绩快报，净利润同比 {r.yoy_net_profit}%",
                          {"yoy_net_profit": r.yoy_net_profit}))
        x = self._read("stk_holdertrade", ["ts_code", "ann_date", "holder_name", "in_de", "change_ratio"], tk, lo, hi)
        src["stk_holdertrade"] = "ok" if x is not None else "missing: 没有 stk_holdertrade 快照"
        for r in (x.itertuples() if x is not None else ()):
            add(EventItem(r.ts_code, _iso(r.ann_date), "stk_holdertrade", "holder_trade",
                          f"tushare:stk_holdertrade:{r.ts_code}:{r.ann_date}:{r.holder_name}",
                          f"{r.holder_name} {'减持' if r.in_de == 'DE' else '增持'} {r.change_ratio}%",
                          {"in_de": r.in_de, "change_ratio": r.change_ratio, "holder_name": r.holder_name}))
        x = self._read("namechange", ["ts_code", "ann_date", "name", "start_date"], tk, lo, hi)
        src["namechange"] = "ok" if x is not None else "missing: 没有 namechange 快照"
        for r in (x.itertuples() if x is not None else ()):
            add(EventItem(r.ts_code, _iso(r.ann_date), "namechange", "namechange",
                          f"tushare:namechange:{r.ts_code}:{r.start_date}", f"证券简称变更为 {r.name}", {"name": r.name}))
        p = self._latest("share_float")
        if p is None:
            src["share_float"] = "missing: 没有 share_float 快照"
        else:
            x = pd.read_parquet(p, columns=["ts_code", "ann_date", "float_date", "float_ratio"],
                                filters=[("ts_code", "in", tk), ("float_date", ">", hi), ("float_date", "<=", _ymd(unlock_end))])
            x = x[x["ann_date"].astype(str).str.replace("-", "").str.slice(0, 8) <= hi]
            src["share_float"] = "ok"
            for t, g in x.groupby("ts_code"):
                tot = float(pd.to_numeric(g["float_ratio"], errors="coerce").sum())
                add(EventItem(t, _iso(g["ann_date"].astype(str).max()), "share_float", "unlock",
                              f"tushare:share_float:{t}:{hi}:to{_ymd(unlock_end)}",
                              f"{_iso(g['float_date'].min())}～{_iso(g['float_date'].max())} 解禁合计 {tot:.2f}%",
                              {"float_ratio_sum": tot, "float_dates": sorted({_iso(v) for v in g["float_date"]})}))
        self._cninfo(tk, start, d, add, src)
        self._daily(tk, start, d, ev, add, src)
        return ev, src

    def _cninfo(self, tk, start, d, add, src) -> None:
        from quantmind.line_a.event_monitor import cninfo_ts_code
        from quantmind.line_a.evidence.ann_types import classify_title
        parts = self.lake / "text/cninfo/_parts"
        days = pd.date_range(pd.Timestamp(start), d, freq="D")
        files = [(x, parts / f"{_ymd(x)}.parquet") for x in days]
        have = [(x, f) for x, f in files if f.exists()]
        if not have:
            src["cninfo"] = "missing: 窗口内没有巨潮公告元数据"
            return
        codes = sorted({t.split(".")[0] for t in tk})
        src["cninfo"] = "ok"                              # 周末 / 节假日没有文件是正常的
        want = set(tk)
        for x, f in have:
            df = pd.read_parquet(f, columns=["announcementId", "secCode", "announcementTitle"],
                                 filters=[("secCode", "in", codes)])
            for aid, sec, title in zip(df["announcementId"], df["secCode"], df["announcementTitle"], strict=True):
                t = cninfo_ts_code(sec)
                if t not in want:
                    continue
                c = classify_title(str(title))
                if c.is_summary_or_meta or c.event_type == "other" or c.importance == "routine":
                    continue
                add(EventItem(t, str(x.date()), "cninfo", "cninfo", f"cninfo:ann:{aid}", str(title)[:80],
                              {"event_type": c.event_type, "stage": c.stage, "importance": c.importance, "type_rule": c.type_rule}))

    def _day_outputs(self, ds: str) -> dict:
        """与 api_analytics.day_outputs 同一读法（最后修改的 day_*.json 的 outputs），但以 self.out 为根（测试可注入）。"""
        runs = sorted((self.out / "runs" / ds).glob("day_*.json"), key=lambda p: p.stat().st_mtime)
        return json.loads(runs[-1].read_text(encoding="utf-8"))["outputs"] if runs else {}

    def _daily(self, tk, start, d, ev, add, src) -> None:
        runs = [r for r in self.runs if pd.Timestamp(start) <= r <= d]
        if not runs:
            have = sorted(self.runs)
            span = f"已有的每日运行是 {have[0].date()} ～ {have[-1].date()}" if have else "还没有任何每日运行"
            src["bypass"] = src["brain"] = f"missing: 窗口内没有每日运行（{span}）"
            return
        seen = {e.evidence_id for v in ev.values() for e in v}
        n_by, n_br = 0, 0
        for r in runs:
            ds = str(r.date())
            o = self._day_outputs(ds)
            if "bypass" in o:
                n_by += 1
                b = pd.read_parquet(o["bypass"])
                for row in b[b["ticker"].isin(tk)].itertuples():
                    ids = [str(i) for i in row.evidence_ids]
                    new = [i for i in ids if i not in seen]
                    if not new:
                        continue                         # 这天旁路的证据已经被上面的来源覆盖
                    add(EventItem(row.ticker, ds, "bypass", "bypass", f"bypass:{ds}:{row.ticker}",
                                  "旁路事件监测：" + "；".join(str(s) for s in list(row.summaries)[:2]),
                                  {"importance": row.importance, "rules": row.rules, "evidence_ids": new}))
            pk = pick(ds, "brain_memo.json", self.out, claude=self.claude_out, usable=memo_usable, allow_claude=READ_CLAUDE_BRAIN)
            p = pk.path
            if p is not None:
                n_br += 1
                memo = json.loads(p.read_text(encoding="utf-8"))
                extra = {} if pk.is_primary else {"root": pk.root.name}
                for f in memo.get("flags", []):
                    if f.get("ticker") in tk:
                        add(EventItem(f["ticker"], ds, "brain", "brain", f"brain:{ds}:{f['ticker']}",
                                      f"Agent 大脑标记 {f.get('action')}：{str(f.get('reason', ''))[:60]}",
                                      {"action": f.get("action"), "evidence_ids": f.get("evidence_ids", [])} | extra))
        src["bypass"] = "ok" if n_by else "missing: 窗口内的运行日没有 bypass 产物"
        src["brain"] = "ok" if n_br else "missing: 窗口内的运行日没有 Agent 大脑备忘"
