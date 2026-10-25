"""quantmind.v2.holdings.store — 个人持仓账本（本机 SQLite，不进 git，不发给任何外部模型）.

表（schema 版本记在 PRAGMA user_version，迁移逐版本执行、只增不删）：
- accounts：账户名、风格偏好（稳健 / 均衡 / 激进 / 共识）、本金（可空）、已开通板块（v2 起）、备注；
- lots：持仓批次 = 一次买入（或公司行为带来的股份）：代码、买入日、股数、价格、费用、来源、买入逻辑、标签；
- transactions：交易流水（buy / sell / dividend / adjust），股数和成本只以流水为准；每个批次有一条对应流水（lot_id），
  批次的增删改在同一个数据库事务里同步改流水；
- watchlist：关注（focus）与模拟持仓（simulated，带模拟股数 / 价格 / 日期），和真实持仓分开标记。
校验：代码 ^\\d{6}\\.(SH|SZ|BJ)$ 且在股票代码表里、交易日在上市期间；日期是交易日且不晚于今天；价格为正、费用非负；
买入股数按申报单位（sim_account.LOT：主板 / 创业板 100 股整数倍，科创板 ≥ 200 股按 1 股递增，北交所 ≥ 100 股按 1 股递增）；
公司行为带来的零股（来源 corporate_action / 流水 adjust）不受整手限制；卖出不超过当天可卖（T+1），部分卖出按申报单位，
零股要一次卖完；任何改动后重放该股票的全部流水，出现矛盾（例如删掉买入后卖出变得超卖）就整体回滚。
数据库路径：环境变量 QM_V2_HOLDINGS_DB，默认 ~/.local/share/quantmind/personal/holdings.sqlite——在所有 git 仓库之外
（Judge P0.1：数据根在主检出的 git 工作区里，没有可靠的忽略规则保护）；目录 700、文件 600。
测试进程（PYTEST_CURRENT_TEST）拒绝打开默认路径。日志里不写持仓内容。
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import sqlite3
from contextlib import contextmanager, suppress
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from quantmind.line_a.sim_account import LOT, board_of
from quantmind.v2.holdings.refdata import TICKER_RE, RefData, load_refdata
from quantmind.v2.holdings.valuation import replay, value_account

DEFAULT_DB = Path("/home/lenovo/.local/share/quantmind/personal/holdings.sqlite")
ENV_DB = "QM_V2_HOLDINGS_DB"
STYLES = ("稳健", "均衡", "激进", "共识")
BOARDS = ("MAIN", "CHINEXT", "STAR", "BSE")
TXN_TYPES = ("buy", "sell", "dividend", "adjust")
ORIGINS = ("buy", "corporate_action")
WATCH_KINDS = ("focus", "simulated")
CSV_KINDS = ("lots", "transactions", "watchlist")
MAX_TEXT, MAX_TAGS, MAX_TAG_LEN = 2000, 20, 32

MIGRATIONS: list[tuple[int, list[str]]] = [
    (1, [
        """CREATE TABLE accounts (
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             name TEXT NOT NULL UNIQUE,
             style_preference TEXT NOT NULL CHECK (style_preference IN ('稳健','均衡','激进','共识')),
             capital REAL CHECK (capital IS NULL OR capital > 0),
             note TEXT,
             created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""",
        """CREATE TABLE lots (
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
             ticker TEXT NOT NULL, buy_date TEXT NOT NULL,
             shares REAL NOT NULL CHECK (shares > 0), price REAL NOT NULL CHECK (price >= 0),
             fees REAL NOT NULL DEFAULT 0 CHECK (fees >= 0),
             origin TEXT NOT NULL DEFAULT 'buy' CHECK (origin IN ('buy','corporate_action')),
             rationale TEXT, tags TEXT NOT NULL DEFAULT '[]', note TEXT,
             created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""",
        """CREATE TABLE transactions (
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
             ticker TEXT NOT NULL,
             type TEXT NOT NULL CHECK (type IN ('buy','sell','dividend','adjust')),
             trade_date TEXT NOT NULL, price REAL, shares REAL NOT NULL DEFAULT 0,
             fees REAL NOT NULL DEFAULT 0 CHECK (fees >= 0),
             lot_id INTEGER REFERENCES lots(id) ON DELETE CASCADE,
             note TEXT, created_at TEXT NOT NULL)""",
        """CREATE TABLE watchlist (
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
             ticker TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('focus','simulated')),
             sim_shares REAL, sim_price REAL, sim_date TEXT,
             rationale TEXT, tags TEXT NOT NULL DEFAULT '[]',
             created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
             UNIQUE (account_id, ticker, kind))""",
    ]),
    (2, [
        "ALTER TABLE accounts ADD COLUMN boards TEXT NOT NULL DEFAULT 'MAIN,CHINEXT'",
        "CREATE INDEX IF NOT EXISTS ix_txn_acct_ticker ON transactions(account_id, ticker, trade_date)",
        "CREATE INDEX IF NOT EXISTS ix_lots_acct_ticker ON lots(account_id, ticker)",
        "CREATE INDEX IF NOT EXISTS ix_watch_acct ON watchlist(account_id)",
    ]),
]
SCHEMA_VERSION = MIGRATIONS[-1][0]


class ValidationError(ValueError):
    def __init__(self, errors: list[dict]):
        self.errors = errors
        super().__init__("; ".join(f"{e.get('field')}: {e.get('msg')}" for e in errors))


class NotFoundError(KeyError):
    pass


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def db_path(path: str | Path | None = None) -> Path:
    p = Path(path or os.environ.get(ENV_DB) or DEFAULT_DB).expanduser().resolve()
    if os.environ.get("PYTEST_CURRENT_TEST") and p == DEFAULT_DB.resolve():
        raise RuntimeError(f"测试不能打开真实持仓库；请设置 {ENV_DB} 指向临时文件")
    return p


def migrate(conn: sqlite3.Connection, upto: int | None = None) -> int:
    """把数据库升级到最新版本（或 upto 版本，测试用）；返回升级后的版本号。
    每个版本在一个事务里执行（SQLite 的 DDL 可以回滚），失败时这一版整体不生效。连接需为 isolation_level=None。"""
    cur = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    for v, stmts in MIGRATIONS:
        if v <= cur or (upto is not None and v > upto):
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            for s in stmts:
                conn.execute(s)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (v, _now()))
            conn.execute(f"PRAGMA user_version = {int(v)}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        cur = v
    return cur


# ---------------------------------------------------------------------------- 校验
class _V:
    """收集一次请求里的全部校验错误，一起返回。"""

    def __init__(self, ref: RefData):
        self.ref = ref
        self.errors: list[dict] = []
        self.warnings: list[str] = []

    def err(self, field: str, msg: str) -> None:
        self.errors.append({"field": field, "msg": msg})

    def raise_if(self) -> None:
        if self.errors:
            raise ValidationError(self.errors)

    def ticker(self, t, field="ticker") -> str | None:
        s = str(t or "").strip().upper()
        if not TICKER_RE.match(s):
            self.err(field, "代码格式应为 6 位数字 + .SH / .SZ / .BJ")
            return None
        if not self.ref.has_ticker(s):
            self.err(field, f"{s} 不在股票代码表（stock_basic_full）里")
            return None
        return s

    def date(self, x, field, ticker: str | None = None) -> pd.Timestamp | None:
        d = parse_date(x)
        if d is None:
            self.err(field, "日期格式应为 YYYY-MM-DD")
            return None
        if d > self.ref.today:
            self.err(field, f"{d.date()} 晚于今天 {self.ref.today.date()}")
            return None
        start = self.ref.trading_days[0] if len(self.ref.trading_days) else None
        if start is not None and d < start:            # 交易日历从 2019-01-02 起：更早的日期只能检查是不是工作日
            if d.weekday() >= 5:
                self.err(field, f"{d.date()} 是周末")
                return None
            self.warnings.append(f"{d.date()} 早于交易日历起点 {start.date()}，只检查了是否工作日")
        elif not self.ref.is_trading_day(d):
            self.err(field, f"{d.date()} 不是交易日")
            return None
        if ticker:
            why = self.ref.listed_on(ticker, d)
            if why:
                self.err(field, why)
                return None
        return d

    def number(self, x, field, *, positive=False, nonneg=False, allow_none=False) -> float | None:
        if x is None or (isinstance(x, str) and not x.strip()):
            if not allow_none:
                self.err(field, "必填")
            return None
        try:
            v = float(x)
        except (TypeError, ValueError):
            self.err(field, "应为数字")
            return None
        if not math.isfinite(v):
            self.err(field, "应为有限数字")
            return None
        if positive and v <= 0:
            self.err(field, "应大于 0")
            return None
        if nonneg and v < 0:
            self.err(field, "不能为负")
            return None
        return v

    def buy_shares(self, n: float | None, ticker: str | None, field="shares") -> None:
        if n is None or ticker is None:
            return
        if abs(n - round(n)) > 1e-9:
            self.err(field, "股数应为整数")
            return
        b = board_of(ticker)
        lo, step = LOT.get(b, (100, 100))
        k = int(round(n))
        if k < lo or (k - lo) % step:
            rule = f"{lo} 股的整数倍" if lo == step else f"至少 {lo} 股、按 {step} 股递增"
            self.err(field, f"{ticker}（{b}）买入股数应为 {rule}；送转等公司行为带来的零股请用来源 corporate_action / 流水 adjust 记录")

    def text(self, x, field, *, required=False) -> str | None:
        if x is None or not str(x).strip():
            if required:
                self.err(field, "必填")
            return None
        s = str(x).strip()
        if len(s) > MAX_TEXT:
            self.err(field, f"不超过 {MAX_TEXT} 字")
            return None
        return s

    def tags(self, x, field="tags") -> list[str]:
        if x is None or x == "":
            return []
        if isinstance(x, str):
            x = [t for t in (s.strip() for s in x.replace("；", ";").split(";")) if t]
        if not isinstance(x, list | tuple) or not all(isinstance(t, str) for t in x):
            self.err(field, "应为字符串列表")
            return []
        x = [t.strip() for t in x if t.strip()]
        if len(x) > MAX_TAGS or any(len(t) > MAX_TAG_LEN for t in x):
            self.err(field, f"最多 {MAX_TAGS} 个标签、每个不超过 {MAX_TAG_LEN} 字")
            return []
        return list(dict.fromkeys(x))

    def boards(self, x) -> str | None:
        if x is None:
            return None
        items = x.split(",") if isinstance(x, str) else list(x)
        items = [str(b).strip().upper() for b in items if str(b).strip()]
        bad = [b for b in items if b not in BOARDS]
        if bad or not items:
            self.err("boards", f"板块只能是 {','.join(BOARDS)} 的非空子集")
            return None
        return ",".join(b for b in BOARDS if b in items)


_DATE_RE = re.compile(r"^(\d{4})-?(\d{2})-?(\d{2})$")


def parse_date(x) -> pd.Timestamp | None:
    """YYYY-MM-DD / YYYYMMDD 字符串，或 date / datetime / Timestamp；其他格式返回 None。"""
    if isinstance(x, (pd.Timestamp, datetime, date)):
        return pd.Timestamp(x).normalize()
    m = _DATE_RE.match(str(x or "").strip())
    if not m:
        return None
    try:
        return pd.Timestamp(datetime(int(m[1]), int(m[2]), int(m[3])))
    except ValueError:
        return None


def sell_lot_ok(ticker: str, n: float, held: float) -> str | None:
    """部分卖出的申报单位：主板 / 创业板 100 股整数倍（可连同全部零股一起卖）；科创板 ≥ 200 股、北交所 ≥ 100 股；
    全部卖出总是允许（零股一次卖完）。不满足时返回原因。"""
    if abs(n - held) <= 1e-6:
        return None
    if abs(n - round(n)) > 1e-9:
        return "部分卖出的股数应为整数"
    b = board_of(ticker)
    lo, step = LOT.get(b, (100, 100))
    k = int(round(n))
    if step == lo:                                   # 主板 / 创业板
        odd = int(round(held)) % step
        if k % step == 0 or (k >= odd and (k - odd) % step == 0):
            return None
        return f"{b} 部分卖出应为 {step} 股整数倍（零股 {odd} 股须一次卖完）"
    if k >= lo:
        return None
    return f"{b} 部分卖出至少 {lo} 股；不足 {lo} 股的余额须一次全部卖出"


# ---------------------------------------------------------------------------- 账本
class HoldingsStore:
    def __init__(self, path: str | Path | None = None, *, refdata: RefData | None = None, prices=None):
        self.path = db_path(path)
        self._ref = refdata
        self.prices = prices                      # 可选：用于买卖价格是否落在当日最高最低价之间的提示
        new = not self.path.exists()
        if new:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with suppress(OSError):
                os.chmod(self.path.parent, 0o700)
        with self._conn() as c:
            self.version = migrate(c)
        if new:
            with suppress(OSError):
                os.chmod(self.path, 0o600)

    @classmethod
    def open_existing(cls, path: str | Path | None = None, **kw) -> HoldingsStore | None:
        """只读场景用：库文件不存在就返回 None，不创建文件（只读接口不应在默认路径建库）。"""
        return cls(path, **kw) if db_path(path).exists() else None

    @property
    def ref(self) -> RefData:
        if self._ref is None:
            self._ref = load_refdata()
        return self._ref

    @contextmanager
    def _conn(self):
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)      # 手动控制事务
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def _tx(self):
        with self._conn() as c:
            try:
                c.execute("BEGIN IMMEDIATE")
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------ 账户
    @staticmethod
    def _acct_row(r) -> dict:
        d = dict(r)
        d["boards"] = d.get("boards", "MAIN,CHINEXT").split(",")
        return d

    def _account_id(self, c, account) -> int:
        if isinstance(account, int) or (isinstance(account, str) and account.isdigit()):
            r = c.execute("SELECT id FROM accounts WHERE id = ?", (int(account),)).fetchone()
        else:
            r = c.execute("SELECT id FROM accounts WHERE name = ?", (str(account),)).fetchone()
        if r is None:
            raise NotFoundError(f"账户不存在：{account}")
        return int(r["id"])

    def create_account(self, name, style_preference, capital=None, boards=None, note=None) -> dict:
        v = _V(self.ref)
        nm = v.text(name, "name", required=True)
        if nm and (len(nm) > 64 or nm.isdigit()):
            v.err("name", "账户名不超过 64 字且不能是纯数字")
        if style_preference not in STYLES:
            v.err("style_preference", f"只能是 {' / '.join(STYLES)}")
        cap = v.number(capital, "capital", positive=True, allow_none=True)
        bd = v.boards(boards) if boards is not None else "MAIN,CHINEXT"
        nt = v.text(note, "note")
        v.raise_if()
        with self._tx() as c:
            if c.execute("SELECT 1 FROM accounts WHERE name = ?", (nm,)).fetchone():
                raise ValidationError([{"field": "name", "msg": "账户名已存在"}])
            now = _now()
            cur = c.execute("INSERT INTO accounts(name, style_preference, capital, boards, note, created_at, updated_at) "
                            "VALUES (?,?,?,?,?,?,?)", (nm, style_preference, cap, bd, nt, now, now))
            return self._acct_row(c.execute("SELECT * FROM accounts WHERE id = ?", (cur.lastrowid,)).fetchone())

    def list_accounts(self) -> list[dict]:
        with self._conn() as c:
            return [self._acct_row(r) for r in c.execute("SELECT * FROM accounts ORDER BY id")]

    def get_account(self, account) -> dict:
        with self._conn() as c:
            return self._acct_row(c.execute("SELECT * FROM accounts WHERE id = ?", (self._account_id(c, account),)).fetchone())

    def update_account(self, account, **fields) -> dict:
        v = _V(self.ref)
        sets: dict = {}
        for k, x in fields.items():
            if k == "name":
                nm = v.text(x, "name", required=True)
                if nm and (len(nm) > 64 or nm.isdigit()):
                    v.err("name", "账户名不超过 64 字且不能是纯数字")
                sets["name"] = nm
            elif k == "style_preference":
                if x not in STYLES:
                    v.err(k, f"只能是 {' / '.join(STYLES)}")
                sets[k] = x
            elif k == "capital":
                sets[k] = v.number(x, k, positive=True, allow_none=True)
            elif k == "boards":
                sets[k] = v.boards(x)
            elif k == "note":
                sets[k] = v.text(x, k)
            else:
                v.err(k, "不能修改的字段")
        v.raise_if()
        with self._tx() as c:
            aid = self._account_id(c, account)
            if "name" in sets and c.execute("SELECT 1 FROM accounts WHERE name = ? AND id <> ?", (sets["name"], aid)).fetchone():
                raise ValidationError([{"field": "name", "msg": "账户名已存在"}])
            if sets:
                cols = ", ".join(f"{k} = ?" for k in sets)
                c.execute(f"UPDATE accounts SET {cols}, updated_at = ? WHERE id = ?", (*sets.values(), _now(), aid))
            return self._acct_row(c.execute("SELECT * FROM accounts WHERE id = ?", (aid,)).fetchone())

    def delete_account(self, account) -> dict:
        with self._tx() as c:
            aid = self._account_id(c, account)
            n = {t: c.execute(f"SELECT COUNT(*) FROM {t} WHERE account_id = ?", (aid,)).fetchone()[0]
                 for t in ("lots", "transactions", "watchlist")}
            c.execute("DELETE FROM accounts WHERE id = ?", (aid,))
            return {"deleted_account": aid, "cascade": n}

    # ------------------------------------------------------------ 流水与一致性
    def _txns(self, c, aid: int, ticker: str | None = None) -> list[dict]:
        q = "SELECT * FROM transactions WHERE account_id = ?" + (" AND ticker = ?" if ticker else "")
        rows = c.execute(q + " ORDER BY trade_date, id", (aid, ticker) if ticker else (aid,)).fetchall()
        return [dict(r) for r in rows]

    def _check(self, c, aid: int, ticker: str) -> None:
        """重放这只股票的全部流水：出现超卖、调整为负等矛盾就拒绝本次改动（调用方在事务里，异常即回滚）。"""
        tx = self._txns(c, aid, ticker)
        st = replay(ticker, tx, self.ref.corporate_actions(ticker))
        if st.errors:
            raise ValidationError([{"field": "transactions", "msg": e} for e in st.errors])
        # 部分卖出的申报单位：按重放到这笔卖出时的可卖股数检查（与重放的同日顺序一致：除权 → 分红 → 调整 → 卖出 → 买入）
        for s in st.sell_checks:
            why = sell_lot_ok(ticker, float(s["shares"]), float(s["held"]))
            if why:
                raise ValidationError([{"field": "shares", "msg": f"{s['date'].date()} 卖出 {s['shares']:g} 股：{why}"}])

    def _price_warnings(self, ticker: str, d: pd.Timestamp, price: float | None) -> list[str]:
        if self.prices is None or price is None or price <= 0:
            return []
        h = self.prices.history(ticker, d, d)
        if h.empty:
            return [f"{d.date()} 价格面板里没有 {ticker} 的行情（停牌？），无法核对价格"]
        lo, hi = float(h["low"].iloc[0]), float(h["high"].iloc[0])
        if price < lo - 1e-6 or price > hi + 1e-6:
            return [f"价格 {price:g} 不在 {d.date()} 的最低 {lo:g} ～ 最高 {hi:g} 之间（若填的是含费成本价可忽略）"]
        return []

    # ------------------------------------------------------------ 持仓批次
    @staticmethod
    def _lot_row(r) -> dict:
        d = dict(r)
        d["tags"] = json.loads(d.get("tags") or "[]")
        return d

    def _validate_lot(self, v: _V, f: dict) -> dict:
        ticker = v.ticker(f.get("ticker"))
        origin = f.get("origin") or "buy"
        if origin not in ORIGINS:
            v.err("origin", f"只能是 {' / '.join(ORIGINS)}")
        n = v.number(f.get("shares"), "shares", positive=True)
        if origin == "buy":
            v.buy_shares(n, ticker)
            if f.get("fees") in (None, ""):
                v.warnings.append("没有填写买入费用，按 0 记（成本会略偏低）")
        return {"ticker": ticker, "origin": origin, "buy_date": v.date(f.get("buy_date"), "buy_date", ticker), "shares": n,
                "price": v.number(f.get("price"), "price", positive=origin == "buy", nonneg=True,
                                  allow_none=origin == "corporate_action") or 0.0,
                "fees": v.number(f.get("fees"), "fees", nonneg=True, allow_none=True) or 0.0,
                "rationale": v.text(f.get("rationale"), "rationale"), "tags": v.tags(f.get("tags")),
                "note": v.text(f.get("note"), "note", required=origin == "corporate_action")}

    def _add_lot(self, c, aid: int, f: dict) -> tuple[int, list[str]]:
        v = _V(self.ref)
        x = self._validate_lot(v, f)
        v.raise_if()
        now = _now()
        d = x["buy_date"].strftime("%Y-%m-%d")
        cur = c.execute("INSERT INTO lots(account_id, ticker, buy_date, shares, price, fees, origin, rationale, tags, note, "
                        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (aid, x["ticker"], d, x["shares"], x["price"], x["fees"], x["origin"], x["rationale"],
                         json.dumps(x["tags"], ensure_ascii=False), x["note"], now, now))
        lid = cur.lastrowid
        typ = "buy" if x["origin"] == "buy" else "adjust"
        c.execute("INSERT INTO transactions(account_id, ticker, type, trade_date, price, shares, fees, lot_id, note, created_at) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?)", (aid, x["ticker"], typ, d, x["price"], x["shares"], x["fees"], lid, x["note"], now))
        self._check(c, aid, x["ticker"])
        return lid, v.warnings + self._price_warnings(x["ticker"], x["buy_date"], x["price"] if x["origin"] == "buy" else None)

    def add_lot(self, account, **f) -> dict:
        with self._tx() as c:
            aid = self._account_id(c, account)
            lid, warn = self._add_lot(c, aid, f)
            return self._lot_row(c.execute("SELECT * FROM lots WHERE id = ?", (lid,)).fetchone()) | {"warnings": warn}

    def list_lots(self, account) -> list[dict]:
        with self._conn() as c:
            aid = self._account_id(c, account)
            return [self._lot_row(r) for r in c.execute("SELECT * FROM lots WHERE account_id = ? ORDER BY buy_date, id", (aid,))]

    def get_lot(self, lot_id: int) -> dict:
        with self._conn() as c:
            r = c.execute("SELECT * FROM lots WHERE id = ?", (int(lot_id),)).fetchone()
            if r is None:
                raise NotFoundError(f"批次不存在：{lot_id}")
            return self._lot_row(r)

    def update_lot(self, lot_id: int, **f) -> dict:
        if "ticker" in f or "origin" in f:
            raise ValidationError([{"field": "ticker/origin", "msg": "不能修改代码或来源；请删除后重新录入"}])
        with self._tx() as c:
            r = c.execute("SELECT * FROM lots WHERE id = ?", (int(lot_id),)).fetchone()
            if r is None:
                raise NotFoundError(f"批次不存在：{lot_id}")
            cur = self._lot_row(r)
            merged = {k: cur[k] for k in ("ticker", "origin", "buy_date", "shares", "price", "fees", "rationale", "tags", "note")}
            unknown = [k for k in f if k not in merged]
            if unknown:
                raise ValidationError([{"field": k, "msg": "不能修改的字段"} for k in unknown])
            merged.update(f)
            v = _V(self.ref)
            x = self._validate_lot(v, merged)
            v.raise_if()
            d = x["buy_date"].strftime("%Y-%m-%d")
            c.execute("UPDATE lots SET buy_date=?, shares=?, price=?, fees=?, rationale=?, tags=?, note=?, updated_at=? WHERE id=?",
                      (d, x["shares"], x["price"], x["fees"], x["rationale"], json.dumps(x["tags"], ensure_ascii=False),
                       x["note"], _now(), int(lot_id)))
            c.execute("UPDATE transactions SET trade_date=?, shares=?, price=?, fees=?, note=? WHERE lot_id=?",
                      (d, x["shares"], x["price"], x["fees"], x["note"], int(lot_id)))
            self._check(c, cur["account_id"], cur["ticker"])
            warn = v.warnings + self._price_warnings(cur["ticker"], x["buy_date"], x["price"] if x["origin"] == "buy" else None)
            return self._lot_row(c.execute("SELECT * FROM lots WHERE id = ?", (int(lot_id),)).fetchone()) | {"warnings": warn}

    def delete_lot(self, lot_id: int) -> dict:
        with self._tx() as c:
            r = c.execute("SELECT * FROM lots WHERE id = ?", (int(lot_id),)).fetchone()
            if r is None:
                raise NotFoundError(f"批次不存在：{lot_id}")
            c.execute("DELETE FROM transactions WHERE lot_id = ?", (int(lot_id),))
            c.execute("DELETE FROM lots WHERE id = ?", (int(lot_id),))
            self._check(c, r["account_id"], r["ticker"])
            return {"deleted_lot": int(lot_id)}

    # ------------------------------------------------------------ 交易流水
    def _validate_txn(self, v: _V, f: dict) -> dict:
        typ = f.get("type")
        if typ not in TXN_TYPES:
            v.err("type", f"只能是 {' / '.join(TXN_TYPES)}")
        t = v.ticker(f.get("ticker"))
        d = v.date(f.get("trade_date"), "trade_date", t)
        out = {"type": typ, "ticker": t, "trade_date": d, "note": v.text(f.get("note"), "note", required=typ == "adjust"),
               "fees": v.number(f.get("fees"), "fees", nonneg=True, allow_none=True) or 0.0}
        if typ == "sell":
            out["shares"] = v.number(f.get("shares"), "shares", positive=True)
            out["price"] = v.number(f.get("price"), "price", positive=True)
            if f.get("fees") in (None, ""):
                v.warnings.append("没有填写卖出费用（佣金、印花税等），按 0 记（已实现盈亏会偏高）")
        elif typ == "dividend":
            try:
                _sh = float(f.get("shares")) if f.get("shares") not in (None, "") else 0.0
            except (TypeError, ValueError):
                _sh = None
            if _sh != 0.0:
                v.err("shares", "分红流水的股数填 0；送转股请记 adjust")
            out["shares"] = 0.0
            out["price"] = v.number(f.get("price"), "price", positive=True)      # 每股税前现金红利
            if out["fees"]:
                v.err("fees", "分红流水不记费用")
        elif typ == "adjust":
            n = v.number(f.get("shares"), "shares")
            if n is not None and n == 0:
                v.err("shares", "调整股数不能为 0")
            out["shares"] = n
            out["price"] = v.number(f.get("price"), "price", nonneg=True, allow_none=True)
        return out

    def _add_txn(self, c, aid: int, f: dict) -> tuple[int, list[str]]:
        if f.get("type") == "buy":
            lid, warn = self._add_lot(c, aid, {k: f.get(k) for k in ("ticker", "shares", "price", "fees", "note", "rationale", "tags")}
                                      | {"buy_date": f.get("trade_date"), "origin": "buy"})
            tid = c.execute("SELECT id FROM transactions WHERE lot_id = ?", (lid,)).fetchone()["id"]
            return tid, warn
        v = _V(self.ref)
        x = self._validate_txn(v, f)
        v.raise_if()
        cur = c.execute("INSERT INTO transactions(account_id, ticker, type, trade_date, price, shares, fees, lot_id, note, created_at) "
                        "VALUES (?,?,?,?,?,?,?,NULL,?,?)", (aid, x["ticker"], x["type"], x["trade_date"].strftime("%Y-%m-%d"),
                                                            x["price"], x["shares"], x["fees"], x["note"], _now()))
        self._check(c, aid, x["ticker"])
        return cur.lastrowid, v.warnings + self._price_warnings(x["ticker"], x["trade_date"],
                                                                x["price"] if x["type"] == "sell" else None)

    def add_transaction(self, account, **f) -> dict:
        with self._tx() as c:
            aid = self._account_id(c, account)
            tid, warn = self._add_txn(c, aid, f)
            return dict(c.execute("SELECT * FROM transactions WHERE id = ?", (tid,)).fetchone()) | {"warnings": warn}

    def list_transactions(self, account, ticker: str | None = None) -> list[dict]:
        with self._conn() as c:
            return self._txns(c, self._account_id(c, account), ticker)

    def update_transaction(self, txn_id: int, **f) -> dict:
        with self._tx() as c:
            r = c.execute("SELECT * FROM transactions WHERE id = ?", (int(txn_id),)).fetchone()
            if r is None:
                raise NotFoundError(f"流水不存在：{txn_id}")
            if r["lot_id"] is not None:
                raise ValidationError([{"field": "id", "msg": "这条流水属于持仓批次，请通过批次接口修改"}])
            cur = dict(r)
            bad = [k for k in f if k not in ("trade_date", "price", "shares", "fees", "note")]
            if bad:
                raise ValidationError([{"field": k, "msg": "不能修改的字段"} for k in bad])
            merged = {k: cur[k] for k in ("type", "ticker", "trade_date", "price", "shares", "fees", "note")} | f
            v = _V(self.ref)
            x = self._validate_txn(v, merged)
            v.raise_if()
            c.execute("UPDATE transactions SET trade_date=?, price=?, shares=?, fees=?, note=? WHERE id=?",
                      (x["trade_date"].strftime("%Y-%m-%d"), x["price"], x["shares"], x["fees"], x["note"], int(txn_id)))
            self._check(c, cur["account_id"], cur["ticker"])
            return dict(c.execute("SELECT * FROM transactions WHERE id = ?", (int(txn_id),)).fetchone())

    def delete_transaction(self, txn_id: int) -> dict:
        with self._tx() as c:
            r = c.execute("SELECT * FROM transactions WHERE id = ?", (int(txn_id),)).fetchone()
            if r is None:
                raise NotFoundError(f"流水不存在：{txn_id}")
            if r["lot_id"] is not None:
                c.execute("DELETE FROM lots WHERE id = ?", (r["lot_id"],))       # 级联删除这条流水
            c.execute("DELETE FROM transactions WHERE id = ?", (int(txn_id),))
            self._check(c, r["account_id"], r["ticker"])
            return {"deleted_transaction": int(txn_id), "deleted_lot": r["lot_id"]}

    # ------------------------------------------------------------ 关注 / 模拟持仓
    @staticmethod
    def _watch_row(r) -> dict:
        d = dict(r)
        d["tags"] = json.loads(d.get("tags") or "[]")
        d["simulated"] = d["kind"] == "simulated"
        return d

    def _validate_watch(self, v: _V, f: dict) -> dict:
        kind = f.get("kind", "focus")
        if kind not in WATCH_KINDS:
            v.err("kind", f"只能是 {' / '.join(WATCH_KINDS)}")
        t = v.ticker(f.get("ticker"))
        out = {"ticker": t, "kind": kind, "rationale": v.text(f.get("rationale"), "rationale"), "tags": v.tags(f.get("tags")),
               "sim_shares": None, "sim_price": None, "sim_date": None}
        if kind == "simulated":
            n = v.number(f.get("sim_shares"), "sim_shares", positive=True)
            v.buy_shares(n, t, "sim_shares")
            out["sim_shares"] = n
            out["sim_price"] = v.number(f.get("sim_price"), "sim_price", positive=True)
            d = v.date(f.get("sim_date"), "sim_date", t)
            out["sim_date"] = d.strftime("%Y-%m-%d") if d is not None else None
        elif any(f.get(k) not in (None, "") for k in ("sim_shares", "sim_price", "sim_date")):
            v.err("kind", "只有 simulated 才填模拟股数 / 价格 / 日期")
        return out

    def _add_watch(self, c, aid: int, f: dict) -> int:
        v = _V(self.ref)
        x = self._validate_watch(v, f)
        v.raise_if()
        if c.execute("SELECT 1 FROM watchlist WHERE account_id=? AND ticker=? AND kind=?", (aid, x["ticker"], x["kind"])).fetchone():
            raise ValidationError([{"field": "ticker", "msg": f"{x['ticker']} 已在 {x['kind']} 列表里"}])
        now = _now()
        cur = c.execute("INSERT INTO watchlist(account_id, ticker, kind, sim_shares, sim_price, sim_date, rationale, tags, "
                        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (aid, x["ticker"], x["kind"], x["sim_shares"], x["sim_price"], x["sim_date"], x["rationale"],
                         json.dumps(x["tags"], ensure_ascii=False), now, now))
        return cur.lastrowid

    def add_watch(self, account, **f) -> dict:
        with self._tx() as c:
            wid = self._add_watch(c, self._account_id(c, account), f)
            return self._watch_row(c.execute("SELECT * FROM watchlist WHERE id = ?", (wid,)).fetchone())

    def list_watch(self, account) -> list[dict]:
        with self._conn() as c:
            aid = self._account_id(c, account)
            return [self._watch_row(r) for r in c.execute("SELECT * FROM watchlist WHERE account_id = ? ORDER BY id", (aid,))]

    def update_watch(self, watch_id: int, **f) -> dict:
        with self._tx() as c:
            r = c.execute("SELECT * FROM watchlist WHERE id = ?", (int(watch_id),)).fetchone()
            if r is None:
                raise NotFoundError(f"关注条目不存在：{watch_id}")
            cur = self._watch_row(r)
            bad = [k for k in f if k not in ("sim_shares", "sim_price", "sim_date", "rationale", "tags")]
            if bad:
                raise ValidationError([{"field": k, "msg": "不能修改的字段（代码 / 类型请删除后重建）"} for k in bad])
            merged = {k: cur[k] for k in ("ticker", "kind", "sim_shares", "sim_price", "sim_date", "rationale", "tags")} | f
            v = _V(self.ref)
            x = self._validate_watch(v, merged)
            v.raise_if()
            c.execute("UPDATE watchlist SET sim_shares=?, sim_price=?, sim_date=?, rationale=?, tags=?, updated_at=? WHERE id=?",
                      (x["sim_shares"], x["sim_price"], x["sim_date"], x["rationale"], json.dumps(x["tags"], ensure_ascii=False),
                       _now(), int(watch_id)))
            return self._watch_row(c.execute("SELECT * FROM watchlist WHERE id = ?", (int(watch_id),)).fetchone())

    def delete_watch(self, watch_id: int) -> dict:
        with self._tx() as c:
            if c.execute("DELETE FROM watchlist WHERE id = ?", (int(watch_id),)).rowcount == 0:
                raise NotFoundError(f"关注条目不存在：{watch_id}")
            return {"deleted_watch": int(watch_id)}

    # ------------------------------------------------------------ 持仓与估值
    def txns_by_ticker(self, account, until=None) -> dict[str, list[dict]]:
        with self._conn() as c:
            tx = self._txns(c, self._account_id(c, account))
        out: dict[str, list[dict]] = {}
        for x in tx:
            if until is not None and pd.Timestamp(x["trade_date"]) > pd.Timestamp(until):
                continue
            out.setdefault(x["ticker"], []).append(x)
        return out

    def valuation(self, account, as_of, prices) -> dict:
        acct = self.get_account(account)
        v = value_account(self.txns_by_ticker(account, as_of), as_of, prices, self.ref, capital=acct.get("capital"))
        lots = self.list_lots(account)
        for p in v["positions"]:                          # 买入逻辑 / 标签挂到持仓上（最近一笔批次在前）
            mine = [x for x in lots if x["ticker"] == p["ticker"]]
            p["rationales"] = [{"lot_id": x["id"], "buy_date": x["buy_date"], "rationale": x["rationale"], "tags": x["tags"]}
                               for x in sorted(mine, key=lambda y: y["buy_date"], reverse=True)]
        return v | {"account": {k: acct[k] for k in ("id", "name", "style_preference", "capital", "boards")}}

    # ------------------------------------------------------------ CSV
    CSV_COLS = {
        "lots": ["ticker", "buy_date", "shares", "price", "fees", "origin", "rationale", "tags", "note"],
        "transactions": ["ticker", "type", "trade_date", "shares", "price", "fees", "note"],
        "watchlist": ["ticker", "kind", "sim_shares", "sim_price", "sim_date", "rationale", "tags"],
    }

    def export_csv(self, account, kind: str = "lots") -> str:
        if kind not in self.CSV_COLS:
            raise ValidationError([{"field": "kind", "msg": f"只能是 {' / '.join(self.CSV_COLS)}"}])
        rows = {"lots": self.list_lots, "transactions": self.list_transactions, "watchlist": self.list_watch}[kind](account)
        if kind == "transactions":                        # 批次对应的流水由批次导出，避免导入时重复
            rows = [r for r in rows if r.get("lot_id") is None]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=self.CSV_COLS[kind], extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            r = dict(r)
            if isinstance(r.get("tags"), list):
                r["tags"] = ";".join(r["tags"])
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in self.CSV_COLS[kind]})
        return buf.getvalue()

    def import_csv(self, account, kind: str, text: str, *, dry_run: bool = False) -> dict:
        """整批导入：逐行用同一套校验，任何一行出错整体回滚；dry_run 只校验不写入。"""
        if kind not in self.CSV_COLS:
            raise ValidationError([{"field": "kind", "msg": f"只能是 {' / '.join(self.CSV_COLS)}"}])
        rd = csv.DictReader(io.StringIO(text.lstrip("﻿")))
        miss = [c for c in ("ticker",) + {"lots": ("buy_date", "shares", "price"), "transactions": ("type", "trade_date"),
                                          "watchlist": ("kind",)}[kind] if c not in (rd.fieldnames or [])]
        if miss:
            raise ValidationError([{"field": "header", "msg": f"缺少列：{','.join(miss)}"}])
        rows = [(i + 2, {k: (v.strip() if isinstance(v, str) else v) for k, v in r.items() if k}) for i, r in enumerate(rd)]
        date_col = {"lots": "buy_date", "transactions": "trade_date", "watchlist": None}[kind]
        if date_col:                                   # 按日期、类型排序后导入（先买后卖），行号保留原文件的
            rows.sort(key=lambda x: (str(x[1].get(date_col, "")).replace("-", ""),
                                     {"buy": 4, "sell": 3, "dividend": 1, "adjust": 2}.get(x[1].get("type", "buy"), 5)))
        errors, n = [], 0

        class _RollbackError(Exception):
            pass
        try:
            with self._tx() as c:
                aid = self._account_id(c, account)
                for line, r in rows:
                    for k in ("fees",):
                        if r.get(k) in (None, ""):
                            r[k] = 0.0
                    if kind == "lots" and not r.get("origin"):
                        r["origin"] = "buy"
                    try:
                        c.execute("SAVEPOINT row")
                        if kind == "lots":
                            self._add_lot(c, aid, r)
                        elif kind == "transactions":
                            self._add_txn(c, aid, r)
                        else:
                            self._add_watch(c, aid, {k: (None if v == "" else v) for k, v in r.items()})
                        c.execute("RELEASE row")
                        n += 1
                    except ValidationError as e:
                        c.execute("ROLLBACK TO row")
                        c.execute("RELEASE row")
                        errors += [{"line": line} | x for x in e.errors]
                if errors or dry_run:
                    raise _RollbackError
        except _RollbackError:
            pass
        return {"kind": kind, "rows": len(rows), "imported": 0 if (errors or dry_run) else n, "valid_rows": n,
                "dry_run": dry_run, "errors": errors, "committed": not errors and not dry_run}
