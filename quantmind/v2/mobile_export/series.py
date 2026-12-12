"""图表用的序列数据（S1，设计见 docs/v2/prereg/S1_export_series.md）.

三块，都是往已有文件里加可选字段，不加文件：
- judge/paper_summary.json 的 data.series：三档纸面账户和各自对照的净值指数（起点 1.0000）、回撤百分比、满仓指数；
- research/stock_<代码>.json 的 data.prices：近 60 个交易日相对窗口第一天的涨跌幅（复权），和上名单的日子；
- judge/scoreboard.json 的 data.rows[].progress：前瞻走到第几个周频期、看点在第几期（只是日历算术）。

规矩：
- 出函数的只有比值、百分比、期数、日期。纸面账本的净值和成交额在这里读进来只为了归一化，不往外带；
- 每个数过范围检查（隐私闸看不见裸数字），每一块写进宿主文件之前自己先过一遍隐私闸；
- 任何一部分出任何错：这部分是空，写一句给用户看的原因，宿主文件和整份快照不受影响。异常类型名只进 attach 的返回值
  （run_export 的结果，命令行打到电脑上的导出日志），不进任何导出文件（增补 D1）。
"""
from __future__ import annotations

import contextlib
import math
import re

from quantmind.v2.decision_ledger.freeze import tier_alias
from quantmind.v2.decision_ledger.privacy import find_violation
from quantmind.v2.mobile_export import sources as src
from quantmind.v2.mobile_export import whitelist as wl

MAX_POINTS = 260                    # 纸面序列最多多少个点；超过就等间隔抽点
STOCK_WINDOW = 60                   # 个股走势往回带多少个交易日（含数据日）
MAX_MARKS = 60
MAX_LOOKS = 16
GRID_STEP = 5                       # 周频决策点：每 5 个交易日一个（预登记 M1 第 3 节）
TOL = 1e-6                          # 序列最后一点与同一文件里汇总数的容差
INDEX_CODE = "000300.SH"
MARK_SECTIONS = ("premarket", "paper_orders", "brain")          # 与个股详情同一套段；否决段不逐条展示
TIER_KEY_RE = re.compile(r"^[a-z0-9_]{1,20}\Z")                 # \Z：末尾带换行的键名不认（与 D9 的写法一致）
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")

LEVEL = wl.num(0.01, 100)           # 净值指数。归一化漏做时是五位数以上，过不了
DRAWDOWN = wl.num(-100, 0)
PCT = wl.num(-99.99, 5000)
COUNT = wl.integer(0, 100000)

PAPER_NOTE = "净值是相对各档起始规模的指数（起点 1.0000），不是金额；回撤是相对此前最高点的百分比"
FULL_INDEX_NAME = "满仓沪深 300（首笔成交日开盘买入，扣佣金和滑点；价格指数，不含分红）"
PRICES_NOTE = "相对窗口第一天的涨跌幅（%），按复权因子调整过；不给价位。走势图要新版手机才显示"
PROGRESS_NOTE = "周频期是预登记写定的决策点（每 5 个交易日一个）；看点按段数算；能计入结论的段数由判定报告给出，这里只是日历"   # 不用手机端禁用词（增补 G8）
# 以下都是写给用户看的原因（增补 C1）：说发生了什么、这张图为什么暂时不画。不带程序的词，不带异常类型名；
# 技术细节（只有类型名）只进 attach 的返回值，即电脑上的导出日志（增补 D1）
BLOCKED = "这张图的内容没有通过导出前的隐私检查，暂时不画"          # 不写“这一块”：“一块”会被隐私闸当成金额
OUT_OF_RANGE = "这张图的数据没有通过导出前的数值检查，暂时不画"
FALLBACK = "这张图暂时不画"                         # 原因文字自己过不了隐私闸时换成这一句
PAPER_ERROR = "生成净值图时出了错，这张图暂时不画"
PRICES_ERROR = "生成走势图时出了错，这张图暂时不画"
PROGRESS_ERROR = "计算进度时出了错，进度条暂时不画"
# 进度条不是“图”：被检查拦下、原因过不了隐私闸时用它自己的三句（增补 D4）
PROGRESS_BLOCKED = "进度条的内容没有通过导出前的隐私检查，暂时不画"
PROGRESS_OUT_OF_RANGE = "进度条的数据没有通过导出前的数值检查，暂时不画"
PROGRESS_FALLBACK = "进度条暂时不画"
_FOR_PROGRESS = {BLOCKED: PROGRESS_BLOCKED, OUT_OF_RANGE: PROGRESS_OUT_OF_RANGE}
# 有出错时 ops/health.json 里只加这一句（增补 D1）：ops/ 会原样显示在站长的手机上，所以不带类型名、代码、对象名、处数
CHART_ERRORS_NOTE = "部分图表生成时出了错，暂时不画；详情见电脑上的导出日志"
MAX_LOGGED = 20                                     # 返回的出错清单最多列多少处，超出的合成一条“另有 N 处”


class Unavailable(Exception):  # noqa: N818  不是错误：这部分给不出来，带一句写给页面的原因
    """这一块给不出来。消息是写给页面的一句原因：固定的句子，不带路径、不带金额。"""


# ---------------------------------------------------------------------------- 小工具
def _nums(values, check, digits: int) -> list:
    """逐个取整到 digits 位小数并过范围检查。有一个不过，整块不给。"""
    out = []
    for v in values:
        x = float(v)
        r = check(round(x, digits) + 0.0) if math.isfinite(x) else wl.DROP          # + 0.0：不写 -0.0
        if r is wl.DROP:
            raise Unavailable(OUT_OF_RANGE)
        out.append(r)
    return out


def _count(v) -> int:
    r = COUNT(v)
    if r is wl.DROP:
        raise Unavailable(OUT_OF_RANGE)
    return r


def _date_list(v, maxn: int) -> bool:
    return (isinstance(v, list) and 1 <= len(v) <= maxn and all(isinstance(x, str) and DATE_RE.match(x) for x in v)
            and all(a < b for a, b in zip(v, v[1:], strict=False)))


def _line(v, n: int, lo: float, hi: float, first: float) -> bool:
    return isinstance(v, list) and len(v) == n and all(type(x) is float and math.isfinite(x) and lo <= x <= hi for x in v) and v[0] == first


def _int(v, lo: int = 0, hi: int = 100000) -> bool:
    return type(v) is int and lo <= v <= hi


def _td_ok(v, dates: list) -> bool:
    """td（裁定 D26）：空，或者和 dates 等长的整数数组，第一个 0，严格递增。"""
    return v is None or (isinstance(v, list) and len(v) == len(dates) and all(_int(x) for x in v) and v[0] == 0
                         and all(a < b for a, b in zip(v, v[1:], strict=False)))


def trading_day_offsets(cal, days: list[str]) -> list[int] | None:
    """每个点距第一个点相隔几个交易日（裁定 D26，增补 G7）：完整交易日历上的序号差，不是下标、不是日历日。
    有日期不在日历上时给空，不猜。"""
    try:
        pos = [cal.index(d) for d in days]
    except (LookupError, ValueError):
        return None
    return [_count(p - pos[0]) for p in pos]


def check_block(key: str, b: dict) -> dict:
    """成品再查一遍（增补 A1）：块做好之后、写进宿主文件之前，从头走一遍数值和形状。不依赖 _nums：那一道漏了，这一道还在。"""
    try:
        if key == "series":
            n = b["n_points"]
            ok = (_int(n, 1, MAX_POINTS) and _date_list(b["dates"], MAX_POINTS) and len(b["dates"]) == n and _td_ok(b.get("td"), b["dates"])
                  and b["dates"][0] == b["start"]
                  and b["dates"][-1] == b["end"] and isinstance(b["tiers"], dict) and bool(b["tiers"])
                  and all(_line(t["account"], n, 0.01, 100, 1.0) and _line(t["control"], n, 0.01, 100, 1.0)
                          and (t["full_index"] is None or _line(t["full_index"], n, 0.01, 100, 1.0))
                          and _line(t["account_dd_pct"], n, -100, 0, 0.0) and _line(t["control_dd_pct"], n, -100, 0, 0.0) for t in b["tiers"].values()))
        elif key == "prices":
            n = b["n_points"]
            ok = (_int(n, 2, STOCK_WINDOW) and _date_list(b["dates"], STOCK_WINDOW) and len(b["dates"]) == n and _td_ok(b.get("td"), b["dates"])
                  and b["dates"][-1] == b["through"]
                  and _line(b["pct"], n, -99.99, 5000, 0.0) and isinstance(b["marks"], list) and len(b["marks"]) <= MAX_MARKS)
        elif key == "progress":
            at = [m["at"] for m in b["looks"]]
            ok = (all(_int(b[k]) for k in ("elapsed", "matured", "total")) and b["matured"] <= b["elapsed"] and 1 <= len(at) <= MAX_LOOKS
                  and all(_int(x, 1) for x in at) and all(_int(m["k"], 1) for m in b["looks"]) and all(x < y for x, y in zip(at, at[1:], strict=False))
                  and at[-1] == b["total"] and (b["min_periods"] is None or _int(b["min_periods"])))
        else:
            ok = False
    except (KeyError, TypeError, IndexError, AttributeError):
        ok = False
    if not ok:
        raise Unavailable(OUT_OF_RANGE)
    return b


def _checked(block: dict, key: str) -> dict:
    """块自检：写进宿主文件之前，先把成品的数值和形状再查一遍，再自己过隐私闸。不过就不写这一块，不连累宿主文件。"""
    check_block(key, block)
    if find_violation({key: block}) is not None:
        raise Unavailable(BLOCKED)
    return block


def _dates(col):
    """lake 里的日期列（时间戳，或 YYYYMMDD、YYYY-MM-DD 的字符串）→ 时间戳。与 forward/paper_control.read_index 同一种读法。"""
    import pandas as pd
    return pd.to_datetime(col.astype(str).str.replace("-", "").str.slice(0, 8))


def sample_indices(n: int, max_points: int = MAX_POINTS) -> tuple[list[int], int]:
    """n 个点按预算均匀取成 max_points 个（增补 B3）：第 i 个取下标 i × (n−1) ÷ (m−1) 四舍五入，首尾一定在。

    不取整数步长：那样刚过上限时步长是 2，点数一下子减半。返回（下标，相邻两点最多隔几个）。n 不超过预算时全给。
    """
    if n <= max_points:
        return list(range(n)), 1
    m = max_points
    keep = [(2 * i * (n - 1) + (m - 1)) // (2 * (m - 1)) for i in range(m)]          # 半数进位，整数算，不用浮点
    return keep, math.ceil((n - 1) / (m - 1))


def _note(text: str | None, fallback: str = FALLBACK) -> str | None:
    """原因文字自己也过一遍隐私闸：过不了就换成固定的一句，不让一句原因把宿主文件整份拖下去。"""
    return text if text is None or find_violation({"note": text}) is None else fallback


def _has_data(doc) -> bool:
    return isinstance(doc, dict) and doc.get("status") in ("ok", "stale") and isinstance(doc.get("data"), dict)


# ---------------------------------------------------------------------------- 纸面净值（judge/paper_summary.json）
def read_index(lake, code: str = INDEX_CODE):
    import pandas as pd
    x = pd.read_parquet(lake / "index_daily.parquet", columns=["ts_code", "trade_date", "open", "close"])
    x = x[x["ts_code"] == code].copy()
    x["trade_date"] = _dates(x["trade_date"])
    return x.drop_duplicates("trade_date", keep="last").set_index("trade_date").sort_index()[["open", "close"]]


def paper_series(ctx) -> dict:
    """三档纸面账户、各自的对照、各自口径的满仓指数，都归一化到起点 1.0000。读不到、对不上都抛 Unavailable。"""
    import pandas as pd
    import yaml

    from quantmind.v2.forward import paper_control as pcm
    pc = src.read_json(ctx.paths.data_root / "v2/paper_control" / ctx.d / "paper_control.json")
    if not isinstance(pc, dict) or not isinstance(pc.get("tiers"), dict) or not pc["tiers"]:
        raise Unavailable(f"{ctx.d} 还没有纸面对照的结果，净值图暂时不画")          # 不说“今天”：快照落后时，看的那天不是数据日（增补 D4）
    if not (ctx.paths.lake / "index_daily.parquet").is_file():                  # 整个指数行情文件不在，不只是缺当天
        raise Unavailable("电脑上没有指数行情的数据，净值图暂时不画")
    alias = tier_alias(pc["tiers"])
    idx = read_index(ctx.paths.lake)
    exec_cfg = yaml.safe_load(pcm.FORMAL.read_text(encoding="utf-8"))["execution"]
    dates, tiers = None, {}
    for key in sorted(pc["tiers"]):
        summ = pc["tiers"][key]
        d = ctx.paths.data_root / "ledger" / f"formal_{key}"
        meta = src.read_json(d / "meta.json") if TIER_KEY_RE.match(key) else None
        if not isinstance(meta, dict) or not isinstance(summ, dict):
            raise Unavailable("没有找到纸面账户的账本，净值图暂时不画")
        as_of = meta.get("as_of")
        if as_of != ctx.d:
            shown = as_of if isinstance(as_of, str) and DATE_RE.match(as_of) else None
            if shown is not None and shown < ctx.d:                             # 账本还没跟上数据日
                raise Unavailable(f"纸面账户的账本只更新到 {shown}，还没有到 {ctx.d}，净值图暂时不画")
            raise Unavailable("纸面账户的账本日期和这次的数据日对不上，净值图暂时不画")      # 晚于数据日（补导出旧的一天），或读不出日期（增补 D3）
        base = float(meta["aum"])                                   # 起始规模：只用来做除数，不往外带
        if not math.isfinite(base) or base <= 0:
            raise Unavailable("纸面账户的起始规模读不出来，净值图暂时不画")
        daily = pd.read_parquet(d / "daily.parquet", columns=["date", "equity"])
        daily["date"] = pd.to_datetime(daily["date"])
        daily = daily.set_index("date").sort_index()
        trades = pd.read_parquet(d / "trades.parquet", columns=["date", "side", "gross"])
        flows = pcm.net_flows(trades)
        ctl = pcm.replay(daily.index, base, flows, idx, exec_cfg)
        acct, ctrl = daily["equity"].astype(float) / base, ctl["equity"].astype(float) / base
        days = [str(x.date()) for x in daily.index]
        if not days or days[-1] < ctx.d:
            raise Unavailable(f"纸面账户的每日净值还没有更新到 {ctx.d}，净值图暂时不画")
        if days[-1] != ctx.d:                                                   # 每日净值走到了数据日之后（增补 D3）
            raise Unavailable("纸面账户的每日净值和这次的数据日对不上，净值图暂时不画")
        if dates is None:
            dates = days
        elif days != dates:
            raise Unavailable("三档纸面账户的日期对不齐，净值图暂时不画")
        # 前提（增补 B2）：账本第一天没有成交，第一天的净值就是起始规模，三条线的起点才是 1.0000。不成立时不造一个起点出来
        if len(flows) and flows.index[0] <= daily.index[0]:
            raise Unavailable("纸面账户开账当天就有成交，净值图的起点定不到 1，这张图暂时不画")
        if not abs(float(acct.iloc[0]) - 1.0) <= 1e-9:
            raise Unavailable("纸面账户开账当天的净值不等于起始规模，净值图的起点定不到 1，这张图暂时不画")
        for got, want in ((acct.iloc[-1] - 1, summ.get("account_ret")), (ctrl.iloc[-1] - 1, summ.get("control_ret"))):
            if not isinstance(want, (int, float)) or isinstance(want, bool) or not abs(float(got) - float(want)) <= TOL:
                raise Unavailable("净值图的最后一点和上面的收益数字对不上，为免误导，这张图暂时不画")
        acct_dd, ctrl_dd = (acct / acct.cummax() - 1) * 100, (ctrl / ctrl.cummax() - 1) * 100
        for got, name in ((acct_dd.min() / 100, "account_max_dd"), (ctrl_dd.min() / 100, "control_max_dd")):      # 图上最深的回撤 = 旁边的数（增补 A2）
            want = summ.get(name)
            if isinstance(want, (int, float)) and not isinstance(want, bool) and not abs(float(got) - float(want)) <= TOL:
                raise Unavailable("净值图的最大回撤和上面的回撤数字对不上，为免误导，这张图暂时不画")
        # 满仓指数（增补 A3）：和 forward/paper_control.summarize 的 full_hs300_ret 同一口径：首笔成交日开盘全部买入，扣佣金和滑点
        full, want = None, summ.get("full_hs300_ret")
        if len(flows):
            first = flows.index[0]
            fee = max(float(exec_cfg["commission_rate"]) * base, float(exec_cfg["min_commission"])) + pcm.SLIP_BP / 1e4 * base
            close = idx["close"].reindex(daily.index).astype(float)
            full = ((base - fee) * close / float(idx.at[first, "open"]) / base).where(daily.index >= first, 1.0)
        if (full is None) != (want is None) or (full is not None and (isinstance(want, bool) or not isinstance(want, (int, float))
                                                                      or not abs(float(full.iloc[-1]) - 1 - float(want)) <= TOL)):
            raise Unavailable("满仓沪深 300 这条线和上面的数字对不上，为免误导，这张图暂时不画")
        tiers[alias[key]] = {"account": acct, "control": ctrl, "full_index": full, "account_dd_pct": acct_dd, "control_dd_pct": ctrl_dd}
    n = len(dates)
    # 回撤已经在完整的日序列上算好，这里才抽点。每档账户和对照回撤最深的那一天一定留着（增补 A2）；并列最深取最早的一天。
    # 超过上限时等间隔那部分按 260 − 2 × 档数 个点的预算均匀取（增补 B3），给最深的那几天留出位置
    deepest = sorted({int(t[k].to_numpy().argmin()) for t in tiers.values() for k in ("account_dd_pct", "control_dd_pct")})
    keep, step = sample_indices(n, MAX_POINTS if n <= MAX_POINTS else max(2, MAX_POINTS - 2 * len(tiers)))
    extra = [i for i in deepest if i not in set(keep)]
    keep = sorted({*keep, *extra})
    out = {}
    for name, t in tiers.items():
        out[name] = {"account": _nums(t["account"].iloc[keep], LEVEL, 4), "control": _nums(t["control"].iloc[keep], LEVEL, 4),
                     "full_index": None if t["full_index"] is None else _nums(t["full_index"].iloc[keep], LEVEL, 4),
                     "account_dd_pct": _nums(t["account_dd_pct"].iloc[keep], DRAWDOWN, 2),
                     "control_dd_pct": _nums(t["control_dd_pct"].iloc[keep], DRAWDOWN, 2)}
    picked = [dates[i] for i in keep]
    return {"base": 1.0, "dates": picked, "td": trading_day_offsets(ctx.cal, picked),          # td 按抽出来的日期算：体现真实间隔（D26）
            "tiers": out, "full_index_name": FULL_INDEX_NAME, "start": dates[0], "end": dates[-1],
            "n_days": _count(n), "n_points": _count(len(keep)), "sampled_every": _count(step), "extra_points": _count(len(extra)),
            "max_points": MAX_POINTS}


def _paper(ctx, doc, log: list | None = None) -> None:
    if not _has_data(doc):
        return
    block, note = None, None
    try:
        block, note = _checked(paper_series(ctx), "series"), PAPER_NOTE
    except Unavailable as ex:
        note = str(ex)
    except Exception as ex:  # noqa: BLE001  给用户的话里不带异常；类型名只进导出日志（异常消息可能带内容，不记）
        note = PAPER_ERROR
        _log(log, f"净值图 {type(ex).__name__}")
    doc["data"]["series"], doc["data"]["series_note"] = block, _note(note)


# ---------------------------------------------------------------------------- 个股走势（research/stock_<代码>.json）
def _read_rows(path, columns: list[str], tickers: list[str]):
    """lake 的长表按代码过滤着读：一次一个行组，用行组的统计跳过不含这些代码的；峰值内存是一个行组，不是整张表。"""
    import pandas as pd
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    f = pq.ParquetFile(path)
    col = f.schema_arrow.names.index("ts_code")
    lo, hi = min(tickers), max(tickers)
    want = pa.array(sorted(set(tickers)), type=pa.string())
    parts = []
    for g in range(f.metadata.num_row_groups):
        st = f.metadata.row_group(g).column(col).statistics
        if st is not None and st.has_min_max and (st.max < lo or st.min > hi):
            continue
        t = f.read_row_group(g, columns=columns)
        t = t.filter(pc.is_in(t["ts_code"].cast(pa.string()), value_set=want))
        if t.num_rows:
            parts.append(t.to_pandas())
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=columns)


def stock_frames(ctx, tickers: list[str]) -> dict:
    """这几只票在窗口里的复权收盘。返回 {代码: DataFrame(date 字符串, adj)}；一次读完所有票。"""
    lake = ctx.paths.lake
    if not (lake / "daily.parquet").is_file() or not (lake / "adj_factor.parquet").is_file():
        raise Unavailable("电脑上没有个股行情或复权因子的数据，走势图暂时不画")          # 整个文件不在（增补 D4）
    i = ctx.cal.index(ctx.d)
    days = set(ctx.cal.days[max(0, i - STOCK_WINDOW + 1):i + 1])      # 到数据日为止：之后的行情不带出去
    px = _read_rows(lake / "daily.parquet", ["ts_code", "trade_date", "close"], tickers)
    af = _read_rows(lake / "adj_factor.parquet", ["ts_code", "trade_date", "adj_factor"], tickers)
    for x in (px, af):
        x["date"] = _dates(x["trade_date"]).dt.strftime("%Y-%m-%d")
    px = px[px["date"].isin(days)].drop_duplicates(["ts_code", "date"], keep="last")
    af = af[af["date"].isin(days)].drop_duplicates(["ts_code", "date"], keep="last")
    m = px.merge(af[["ts_code", "date", "adj_factor"]], on=["ts_code", "date"], how="left")
    m["adj"] = m["close"].astype(float) * m["adj_factor"].astype(float)
    return {str(t): g.sort_values("date")[["date", "adj"]].reset_index(drop=True) for t, g in m.groupby("ts_code")}


def stock_marks(ctx, ticker: str, days: list[str]) -> list[dict]:
    """窗口内这只票出现在冻结卡片上的每一天和所在的段。只取 ok 的冻结事件；链不可信时不给。"""
    if not ctx.chain.get("hash_ok"):
        raise Unavailable("决策账本的校验没有通过，走势图暂时不画")
    window = set(days)
    by: dict = {}
    for r in ctx.chain["rows"]:
        if (r.get("kind") == "freeze" and r.get("status") == "ok" and r.get("section") in MARK_SECTIONS and r.get("decision_date") in window
                and any(isinstance(it, dict) and it.get("ticker") == ticker for it in r.get("items") or [])):
            by.setdefault(r["decision_date"], set()).add(r["section"])
    return [{"date": d, "sections": [s for s in MARK_SECTIONS if s in by[d]]} for d in sorted(by)][-MAX_MARKS:]


def stock_prices(ctx, ticker: str, frame) -> dict:
    if frame is None or len(frame) < 2:
        raise Unavailable("这只票最近 60 个交易日里有行情的日子不足两天，走势图暂时不画")
    adj = [float(x) for x in frame["adj"]]
    if any(not math.isfinite(x) or x <= 0 for x in adj):
        raise Unavailable("这只票的行情缺复权因子或收盘价，走势图暂时不画")
    dates = [str(x) for x in frame["date"]]
    i = ctx.cal.index(ctx.d)
    return {"kind": "pct_from_first", "dates": dates, "td": trading_day_offsets(ctx.cal, dates),       # 停牌日也是交易日：td 跳号（D26）
            "pct": _nums(((x / adj[0] - 1) * 100 for x in adj), PCT, 2),
            "window_days": STOCK_WINDOW, "n_points": _count(len(dates)), "through": dates[-1], "complete": dates[-1] == ctx.d,
            "marks": stock_marks(ctx, ticker, ctx.cal.days[max(0, i - STOCK_WINDOW + 1):i + 1])}


def _stocks(ctx, research: dict, log: list | None = None) -> None:
    docs = {name: doc for name, doc in research.items()
            if name.startswith("stock_") and _has_data(doc) and "prices" in doc["data"] and wl.text(12, wl.TICKER_RE)(doc["data"].get("ticker")) is not wl.DROP}
    if not docs:
        return
    frames, failed = {}, None
    try:
        frames = stock_frames(ctx, sorted({doc["data"]["ticker"] for doc in docs.values()}))
    except Unavailable as ex:
        failed = str(ex)
    except Exception as ex:  # noqa: BLE001
        failed = PRICES_ERROR
        _log(log, f"走势图 读行情 {type(ex).__name__}")
    for doc in docs.values():                            # 逐只处理：一只票出错只影响这只票
        block, note = None, failed
        try:
            if failed is None:
                block, note = _checked(stock_prices(ctx, doc["data"]["ticker"], frames.get(doc["data"]["ticker"])), "prices"), PRICES_NOTE
        except Unavailable as ex:
            note = str(ex)
        except Exception as ex:  # noqa: BLE001
            note = PRICES_ERROR
            _log(log, "走势图 " + doc["data"]["ticker"] + " " + type(ex).__name__)       # 不用花括号拼：export-d9 的“代码在前”检查会误判（增补 D2）
        doc["data"]["prices"], doc["data"]["prices_note"] = block, _note(note)


# ---------------------------------------------------------------------------- 前瞻进度（judge/scoreboard.json）
def progress(cal, d: str, o: dict) -> dict:
    """一个对象走到第几个周频期、看点在第几期。只用日历和预登记的常数，不读分数和标签。"""
    first, h, seg, looks, dmin = o.get("first_as_of"), o.get("h_td"), o.get("segment_weeks"), o.get("looks"), o.get("d_min_weeks")
    ints = [h, seg, *(looks if isinstance(looks, list) else [None])]
    if (not isinstance(first, str) or not DATE_RE.match(first) or not isinstance(looks, list) or not 1 <= len(looks) <= MAX_LOOKS
            or any(isinstance(x, bool) or not isinstance(x, int) or not 1 <= x <= 1000 for x in ints) or looks != sorted(set(looks))):
        raise Unavailable("预登记的常数读出来格式不对，进度条暂时不画")
    try:
        i0, i = cal.index(first), cal.index(d)
    except LookupError:
        raise Unavailable("前瞻的起点不在交易日历上，进度条暂时不画") from None

    def due(at: int) -> str | None:                      # 第 at 期（从 1 数）的标签到期日；日历够不着就是空，不猜
        j = i0 + GRID_STEP * (at - 1) + h
        return cal.days[j] if j < len(cal.days) else None
    elapsed = 0 if i < i0 else (i - i0) // GRID_STEP + 1
    matured = 0 if i < i0 + h else (i - i0 - h) // GRID_STEP + 1
    marks = [{"k": _count(k), "at": _count(k * seg), "due": due(k * seg)} for k in looks]
    return {"unit": "周频期", "elapsed": _count(elapsed), "matured": _count(matured), "total": _count(looks[-1] * seg), "looks": marks,
            "min_periods": dmin if COUNT(dmin) is not wl.DROP else None, "next_look": next((m for m in marks if m["at"] > matured), None)}


def _scoreboard(ctx, doc, log: list | None = None) -> None:
    if not _has_data(doc) or not isinstance(doc["data"].get("rows"), list):
        return
    from quantmind.v2.mobile_export import build  # 常数文件的位置只有一处（测试会换它）
    c = src.read_json(build.M1_CONSTANTS)
    objects = c.get("objects") if isinstance(c, dict) and isinstance(c.get("objects"), dict) else {}
    for row in doc["data"]["rows"]:
        block, note = None, None
        try:
            o = objects.get(row.get("object"))
            if not isinstance(o, dict):
                raise Unavailable("没有读到这个对象的预登记常数，进度条暂时不画")
            block, note = _checked(progress(ctx.cal, ctx.d, o), "progress"), PROGRESS_NOTE
        except Unavailable as ex:
            note = _FOR_PROGRESS.get(str(ex), str(ex))                          # 被检查拦下时说“进度条”，不说“这张图”（增补 D4）
        except Exception as ex:  # noqa: BLE001
            note = PROGRESS_ERROR
            name = row.get("object")                                            # 进电脑上的日志：一处一条，不合规的对象名不照抄
            _log(log, f"进度条 {name if wl.text(40)(name) is not wl.DROP else '某个对象'} {type(ex).__name__}")
        row["progress"], row["progress_note"] = block, _note(note, PROGRESS_FALLBACK)


# ---------------------------------------------------------------------------- 入口
def _log(log: list | None, text: str) -> None:
    if log is not None:
        log.append(text)


def _capped(log: list) -> list[str]:
    """返回给导出日志的出错清单：最多 MAX_LOGGED 处，超出的合成一条“另有 N 处”。"""
    return log[:MAX_LOGGED] + ([f"另有 {len(log) - MAX_LOGGED} 处"] if len(log) > MAX_LOGGED else [])


def _log_errors(raw: dict, log: list) -> None:
    """有出错时，ops/health.json 的 notes 里只加一句固定的人话（增补 D1）：ops/ 会原样显示在站长的手机上，
    所以不带类型名、代码、对象名、处数；细节在 attach 的返回值里。没有出错时那个文件一个字节不变。"""
    if not log:
        return
    doc = raw.get("ops", {}).get("health.json")
    if isinstance(doc, dict) and isinstance(doc.get("notes"), list):
        doc["notes"].append(CHART_ERRORS_NOTE)


def attach(ctx, raw: dict) -> list[str]:
    """往已经生成好的文件里加图表用的序列。三块互不影响；任何一块整个出错，别的照常。

    返回出错清单（每处一条，只有类型名，不带异常消息；“缺”不算出错）。它只给导出日志用，不写进任何导出文件（增补 D1）。
    """
    log: list = []
    for name, step in (("净值图", lambda: _paper(ctx, raw.get("judge", {}).get("paper_summary.json"), log)),
                       ("进度条", lambda: _scoreboard(ctx, raw.get("judge", {}).get("scoreboard.json"), log)),
                       ("走势图", lambda: _stocks(ctx, raw.get("research", {}), log))):
        try:
            step()
        except Exception as ex:  # noqa: BLE001  这一层只兜底：里面每一块自己已经写了原因
            log.append(f"{name} 整步 {type(ex).__name__}")
    with contextlib.suppress(Exception):                 # 加不上那句话不能影响导出
        _log_errors(raw, log)
    return _capped(log)
