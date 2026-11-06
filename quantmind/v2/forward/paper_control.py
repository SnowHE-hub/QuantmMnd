"""纸面账户的“沪深 300 + 现金”对照账户（只读账本，写旁路文件）.

问题：纸面账户相对指数的差，有多少来自选股，有多少只是仓位（10 万档有一半是现金）？
账本里的 bench_hs300 是满仓指数，起点还是调仓决策日收盘，而账户在下一个交易日开盘才成交。

做法：资金流镜像。账户每天的净买入金额，在同一天以指数开盘价换成指数份额；净卖出同理；账户没买进的钱留在现金里。
于是对照账户和纸面账户的现金节奏相同，差额只剩“选了这些股票”和“买了指数”的差别。

- 指数：000300.SH 价格指数，不含分红（账户含分红，这个差对账户有利，约每年 2%；现阶段窗口内可忽略但要写明）；
- 现金：不计息，与 sim_account 相同；
- 费用：按 ETF 代理计：佣金与最低佣金取 formal.yaml，另加 5 bp 滑点（wf_costs 最低一档），不收印花税和过户费；每天一笔；
- 账户的现金分红不镜像（指数价格已不含分红，再镜像就成了别人的钱）。

本模块不改委托、不写账本、不碰 sim_account / nav_engine。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

TIERS = ("aum_1e5", "aum_1e6", "aum_1e7")
SLIP_BP = 5.0
INDEX = "000300.SH"
FORMAL = Path(__file__).resolve().parents[3] / "configs/line_a_v2/formal.yaml"


def read_index(root: Path, code: str = INDEX) -> pd.DataFrame:
    x = pd.read_parquet(root / "data/lake/index_daily.parquet", columns=["ts_code", "trade_date", "open", "close"])
    x = x[x["ts_code"] == code].copy()
    x["trade_date"] = pd.to_datetime(x["trade_date"].astype(str).str.replace("-", "").str.slice(0, 8))
    return x.drop_duplicates("trade_date", keep="last").set_index("trade_date").sort_index()[["open", "close"]]


def net_flows(trades: pd.DataFrame) -> pd.Series:
    """账户每天的净买入金额（成交额，不含费用）；正 = 净买入。"""
    if not len(trades):
        return pd.Series(dtype="float64")
    t = trades.assign(date=pd.to_datetime(trades["date"]))
    sign = np.where(t["side"].astype(str) == "buy", 1.0, -1.0)
    return (t.assign(flow=sign * t["gross"].astype(float)).groupby("date")["flow"].sum()).sort_index()


def replay(dates: pd.DatetimeIndex, aum: float, flows: pd.Series, idx: pd.DataFrame, exec_cfg: dict) -> pd.DataFrame:
    """按日重放对照账户。flows 的日期必须都在 dates 里；缺指数行情直接报错，不插值。"""
    rate, floor = float(exec_cfg["commission_rate"]), float(exec_cfg["min_commission"])
    units, cash, fees = 0.0, float(aum), 0.0
    rows = []
    for d in dates:
        if d not in idx.index:
            raise ValueError(f"{d.date()} 没有指数行情")
        f = float(flows.get(d, 0.0))
        if f:
            px = float(idx.at[d, "open"])
            sell_value = min(-f, units * px) if f < 0 else 0.0
            value = f if f > 0 else sell_value
            fee = (max(rate * value, floor) + SLIP_BP / 1e4 * value) if value > 0 else 0.0
            if f > 0:
                value = min(value, max(cash - fee, 0.0))      # 现金不够时少买，不透支
                units += value / px
                cash -= value + fee
            else:
                units -= sell_value / px
                cash += sell_value - fee
            fees += fee
        mv = units * float(idx.at[d, "close"])
        rows.append({"date": d, "equity": cash + mv, "cash": cash, "market_value": mv, "fees_cum": fees})
    return pd.DataFrame(rows).set_index("date")


def summarize(account: pd.Series, control: pd.DataFrame, idx: pd.DataFrame, aum: float, first_trade: pd.Timestamp | None,
              exec_cfg: dict, pool_ew: float | None) -> dict:
    def dd(s):
        return float((s / s.cummax() - 1).min())
    a, c = float(account.iloc[-1] / aum - 1), float(control["equity"].iloc[-1] / aum - 1)
    full = None
    if first_trade is not None:                         # 满仓指数：与账户第一笔成交同一天开盘全部买入
        px0, px1 = float(idx.at[first_trade, "open"]), float(idx.at[account.index[-1], "close"])
        fee = max(float(exec_cfg["commission_rate"]) * aum, float(exec_cfg["min_commission"])) + SLIP_BP / 1e4 * aum
        full = float((aum - fee) * px1 / px0 / aum - 1)
    return {"account_ret": a, "control_ret": c, "account_minus_control": a - c, "full_hs300_ret": full, "cash_ret": 0.0,
            "pool_ew_ret": pool_ew, "account_max_dd": dd(account), "control_max_dd": dd(control["equity"]),
            "control_fees": float(control["fees_cum"].iloc[-1]),
            "avg_exposure": float((control["market_value"] / control["equity"]).iloc[1:].mean()) if len(control) > 1 else 0.0}


def build(root: Path, as_of: str | None = None) -> dict:
    exec_cfg = yaml.safe_load(FORMAL.read_text(encoding="utf-8"))["execution"]
    idx = read_index(root)
    out: dict = {"what": "纸面账户的沪深 300 + 现金对照（资金流镜像）；只读账本，不影响委托",
                 "index": INDEX, "index_note": "价格指数，不含分红；现金不计息", "slippage_bp": SLIP_BP, "tiers": {}}
    for key in TIERS:
        d = root / "data/line_a_v2/ledger" / f"formal_{key}"
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        if as_of and meta["as_of"] != as_of:
            raise ValueError(f"{key} 账本的日期是 {meta['as_of']}，不是 {as_of}")
        out["as_of"] = meta["as_of"]
        daily = pd.read_parquet(d / "daily.parquet", columns=["date", "equity"])
        daily["date"] = pd.to_datetime(daily["date"])
        daily = daily.set_index("date").sort_index()
        trades = pd.read_parquet(d / "trades.parquet", columns=["date", "side", "gross"])
        flows = net_flows(trades)
        unknown = flows.index.difference(daily.index)
        if len(unknown):
            raise ValueError(f"{key}：成交日不在账本日序列里 {list(unknown)[:3]}")
        aum = float(meta["aum"])
        ctl = replay(daily.index, aum, flows, idx, exec_cfg)
        first = flows.index[0] if len(flows) else None
        rec = summarize(daily["equity"], ctl, idx, aum, first, exec_cfg, (meta.get("summary", {}).get("bench") or {}).get("pool_ew"))
        rec |= {"aum": aum, "start": str(daily.index[0].date()), "end": str(daily.index[-1].date()),
                "first_trade": str(first.date()) if first is not None else None, "n_days": len(daily)}
        out["tiers"][key] = rec
    return out


def render(rep: dict) -> str:
    cn = {"aum_1e5": "10 万档", "aum_1e6": "100 万档", "aum_1e7": "1000 万档"}
    L = [f"# 纸面账户对照 · {rep['as_of']}", "",
         "旁路文件，不影响委托、不改账本。对照账户：账户每天的净买入金额当天开盘换成沪深 300，没买进的钱留作现金。",
         f"指数是价格指数、不含分红；现金不计息；对照账户按 ETF 代理扣佣金和 {rep['slippage_bp']:.0f} bp 滑点。", "",
         "| 档 | 纸面账户 | 对照（沪深 300 + 现金） | 账户 − 对照 | 满仓沪深 300 | 现金 | 等权池（账本口径） | 账户最大回撤 | 对照最大回撤 | 平均仓位 |",
         "|---|---|---|---|---|---|---|---|---|---|"]

    def p(x):
        return "—" if x is None else f"{x * 100:+.2f}%"
    for k, t in rep["tiers"].items():
        L.append(f"| {cn[k]} | {p(t['account_ret'])} | {p(t['control_ret'])} | {p(t['account_minus_control'])} | {p(t['full_hs300_ret'])} | "
                 f"{p(t['cash_ret'])} | {p(t['pool_ew_ret'])} | {p(t['account_max_dd'])} | {p(t['control_max_dd'])} | {t['avg_exposure'] * 100:.0f}% |")
    t0 = next(iter(rep["tiers"].values()))
    L += ["", f"窗口 {t0['start']} 到 {t0['end']}，首笔成交 {t0['first_trade']}。等权池是账本里的数：起点是决策日收盘，比账户成交早半天。",
          "窗口很短，只说明这段时间发生了什么，不能用来判断选股是否有效；判定规则见 `docs/v2/prereg/M1_ens_forward_verdict.md`。", ""]
    return "\n".join(L)


def write_sidecar(rep: dict, out_root: Path) -> list[Path]:
    """写到 data/line_a_v2/v2/paper_control/<as_of>/。内容相同就跳过；不同就加序号另存，不覆盖。"""
    d = out_root / rep["as_of"]
    d.mkdir(parents=True, exist_ok=True)
    body = {"paper_control.json": json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            "paper_control.md": render(rep)}
    written = []
    for name, text in body.items():
        p, i = d / name, 0
        while p.exists():
            if p.read_text(encoding="utf-8") == text:
                p = None
                break
            i += 1
            p = d / f"{Path(name).stem}-{i}{Path(name).suffix}"
        if p is not None:
            p.write_text(text, encoding="utf-8")
            written.append(p)
    return written
