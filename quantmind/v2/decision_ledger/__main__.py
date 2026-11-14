"""决策账本命令行. 用法见 docs/v2/prereg/D1_decision_ledger.md。

  python -m quantmind.v2.decision_ledger freeze --auto
  python -m quantmind.v2.decision_ledger freeze --date 2026-11-06 [--allow-backfill]
  python -m quantmind.v2.decision_ledger list [--date D] [--section S]
  python -m quantmind.v2.decision_ledger act --item <item_id> --did 照做|不照做|部分照做 [--falsify 条件] [--fraction 0.5] [--note 说明]
  python -m quantmind.v2.decision_ledger score | verify | report | replay | status | views
  python -m quantmind.v2.decision_ledger void-batch --uid u01 --batch <批号>   作废用户链上一个不完整的批（增补 W16.1）
  python -m quantmind.v2.decision_ledger repair-tail --uid u01               用户链最后一行没写完时，把半行隔离出去（增补 W18.1）
  python -m quantmind.v2.decision_ledger repair-tail --main [--confirm]      主链最后一行没写完时，同样隔离（事后改动 19）；不带 --confirm 只打印
  python -m quantmind.v2.decision_ledger view-check --file 原始响应.json     要原始响应文本（curl -o 或网络面板的响应），不是 JS 转存的 JSON；要本机的盐

没有任何传入时间的参数：frozen_at、recorded_at 只来自系统时钟。
act 的 --item 可以是账本里的决策，也可以是个人页面上的 pv: 编号（写到 views/ 链，能记不能打分）。
设了 QM_DECISION_USER_CHAIN=1（增补 W15.1）时，act 改写到站长自己的链 users/u01/，verify 同时校验每条用户链。没有设时与以前完全相同。
退出码：0 成功；3 最新决策日有段缺源文件；4 链校验失败；2 用法或输入错误；
        5 主链最后一行没有以换行符结束（半行或少换行符）：freeze、score、act 停下，没有写入任何事件；verify 如实写 status.json 后也返回 5；
          要站长本人处理（事后改动 19、20）。
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger import users as us
from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.chain import TAIL_BROKEN, Chain, tail_problem
from quantmind.v2.decision_ledger.freeze import (
    SECTIONS,
    BackfillRefusedError,
    Sources,
    freeze_auto,
    freeze_day,
)
from quantmind.v2.decision_ledger.privacy import PrivacyError, assert_user_text
from quantmind.v2.decision_ledger.report import (
    DID,
    DID_ALIAS,
    UNRECORDED,
    load,
    metrics_with_users,
    user_status,
)
from quantmind.v2.decision_ledger.timing import CST, Calendar, close_of, iso


def write_status(root: Path, chain: Chain, cal: Calendar, d: str, verify: dict | None, *, rows: list | None = None, tail: str | None = None) -> dict:
    """status.json 是给健康检查读的派生文件，不是证据。

    tail 不为空（链的最后一个字节不是换行符）时：rows 是只读完整行的结果，chain 里如实写 verify_ok 假、tail_ok 假和原因（事后改动 20.1）。
    尾巴是好的时候，内容和以前完全相同。
    """
    rows = chain.read() if rows is None else rows
    sec: dict = {}
    for r in rows:
        if r["kind"] == "freeze" and r["decision_date"] == d:
            s = {"status": r["status"], "at": r["frozen_at"], "backfilled": r["backfilled"], "reconstructed": r["reconstructed"]}
            if r["status"] == "ok":
                sec[r["section"]] = s | {"n_items": len(r.get("items", []))}
            elif sec.get(r["section"], {}).get("status") != "ok":
                sec[r["section"]] = s | {"reason": r.get("reason")}
    ok = all(sec.get(x, {}).get("status") == "ok" for x in SECTIONS)
    st = {"run_at": iso(chain.clock()), "decision_date": d, "next_session": cal.next_session(d), "result_visible_at": iso(cal.result_visible_at(d)),
          "all_ok": ok, "n_ok": sum(sec.get(x, {}).get("status") == "ok" for x in SECTIONS), "n_sections": len(SECTIONS),
          "any_backfilled": any(v.get("backfilled") for v in sec.values() if v.get("status") == "ok"), "sections": sec,
          "drift": sorted({r["section"] for r in rows if r["kind"] == "drift" and r["decision_date"] == d}),
          "chain": {"n": len(rows), "head": rows[-1]["hash"] if rows else None, "verify_ok": None if verify is None else verify["ok"]}
          | ({"verify_ok": False, "tail_ok": False, "tail": tail} if tail else {}),
          "views": {"n": sum(r["kind"] == "view" for r in vw.view_chain(root).read()), "salt": vw.salt_status(root)}}
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f"status.{os.getpid()}.tmp"      # 冻结和校验不再共用一把锁，可能同时写
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, root / "status.json")
    return st


def cmd_freeze(a, root: Path, chain: Chain, cal: Calendar) -> int:
    src = Sources()
    if a.auto:
        d, res = freeze_auto(chain, cal, src)
    else:
        if not a.date:
            print("要给 --auto 或 --date", file=sys.stderr)
            return 2
        d = a.date
        try:
            res = {d: freeze_day(chain, cal, src, d, allow_backfill=a.allow_backfill)}
        except (BackfillRefusedError, ValueError) as e:
            print(e, file=sys.stderr)
            return 2
    st = write_status(root, chain, cal, d, None)
    print(json.dumps({"decision_date": d, "runs": res, "n_ok": st["n_ok"], "any_backfilled": st["any_backfilled"]}, ensure_ascii=False))
    return 0 if st["all_ok"] else 3


def cmd_list(a, chain: Chain) -> int:
    items, _s, acts = load(chain.read())
    if us.list_uids(chain.root):                   # 站长的动作：W 之前写在主链里的，加上他自己链里的（增补 W1、W15.6）
        acts = us.merged_actions(chain.read(), [], us.user_chain(chain.root, us.OWNER).read())
    for iid, it in sorted(items.items()):
        if (a.date and it["decision_date"] != a.date) or (a.section and it["section"] != a.section):
            continue
        print(f"{iid}\t{it.get('name') or ''}\t{it['side_class']}\t{'补建' if it['backfilled'] else '实时'}\t用户：{user_status(iid, acts)}")
    return 0


def cmd_act_user(a, root: Path, chain: Chain, cal: Calendar, vchain: Chain, did: str) -> int:
    """增补 W10：命令行的动作写到 u01 的链，client = cli，没有所见版本，没有回执。"""
    try:
        recs, _replay = us.write_action(root, us.OWNER, cal, idem=secrets.token_hex(16), item_id=a.item, view_ref=None, did=did, fraction=a.fraction,
                                        falsify=a.falsify, note=a.note, client="cli", main_rows=chain.read(), view_rows=vchain.read(), clock=chain.clock)
    except PrivacyError:
        print("备注或证伪条件里有金额、股数或资金规模样式的内容，账本不存这些；没有写入。"
              "比例、持有天数、三位以内的价位可以写，价位不带单位，也不要跟在持有、成本、买入这类词后面。", file=sys.stderr)
        return 2
    except us.RefusedError as e:
        print(f"{e}（用 list 查 item_id）", file=sys.stderr)
        return 2
    r = recs[0]
    print(json.dumps({"seq": r["seq"], "recorded_at": r["recorded_at"], "item_id": a.item, "did": did, "late": r["late"], "chain": f"users/{us.OWNER}"},
                     ensure_ascii=False))
    if r["late"]:
        print(f"这条晚于截止 {r['act_deadline']}，标 late=true，只计数，不进照做差。", file=sys.stderr)
    return 0


def cmd_act(a, chain: Chain, cal: Calendar, vchain: Chain) -> int:
    did = DID_ALIAS.get(a.did, a.did)
    if did not in DID:
        print(f"--did 只能是 {'、'.join(DID)}；没做记录就不用记，账本显示“{UNRECORDED}”", file=sys.stderr)
        return 2
    if a.fraction is not None and (did != "部分照做" or not 0 < a.fraction < 1):
        print("--fraction 只用于部分照做，取值在 0 和 1 之间", file=sys.stderr)
        return 2
    if us.enabled():
        return cmd_act_user(a, chain.root, chain, cal, vchain, did)
    if a.item.startswith("pv:"):
        v = vw.find_item(vchain.read(), a.item)
        if v is None:
            print("页面旁路链里没有这个编号（编号来自带账户页面的响应，要部署后才有）", file=sys.stderr)
            return 2
        target, d = vchain, v["decision_date"]
    else:
        items, _s, _a = load(chain.read())
        if a.item not in items:
            print("账本里没有这条决策（用 list 查 item_id）", file=sys.stderr)
            return 2
        target, d = chain, items[a.item]["decision_date"]
    ev = {"kind": "user_action", "item_id": a.item, "decision_date": d, "did": did, "falsify": a.falsify, "fraction": a.fraction, "note": a.note,
          "act_deadline": iso(close_of(cal.next_session(d)))}
    try:
        assert_user_text(a.note)
        assert_user_text(a.falsify)
    except PrivacyError:
        print("备注或证伪条件里有金额、股数或资金规模样式的内容，账本不存这些；没有写入。"
              "比例、持有天数、三位以内的价位可以写，价位不带单位，也不要跟在持有、成本、买入这类词后面。", file=sys.stderr)
        return 2
    r = target.append(ev)
    print(json.dumps({"seq": r["seq"], "recorded_at": r["recorded_at"], "item_id": a.item, "did": did, "late": r["late"]}, ensure_ascii=False))
    if r["late"]:
        print(f"这条晚于截止 {ev['act_deadline']}，标 late=true，只计数，不进照做差。", file=sys.stderr)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="decision_ledger", description="决策账本：冻结、用户动作、打分、校验")
    ap.add_argument("--replay-chain", action="store_true", help="对回放链 replay_t052/ 操作（list、verify、report）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--auto", action="store_true")
    f.add_argument("--date")
    f.add_argument("--allow-backfill", action="store_true")
    li = sub.add_parser("list")
    li.add_argument("--date")
    li.add_argument("--section")
    ac = sub.add_parser("act")
    ac.add_argument("--item", required=True)
    ac.add_argument("--did", required=True)
    ac.add_argument("--falsify")
    ac.add_argument("--fraction", type=float)
    ac.add_argument("--note")
    sub.add_parser("score")
    sub.add_parser("verify")
    rp = sub.add_parser("report")
    rp.add_argument("--include-backfilled", action="store_true")
    sub.add_parser("replay")
    sub.add_parser("status")
    sub.add_parser("views")
    vb = sub.add_parser("void-batch", help="作废用户链上一个不完整的批（增补 W16.1）；只能在电脑上由站长运行")
    vb.add_argument("--uid", required=True)
    vb.add_argument("--batch", required=True)
    rt = sub.add_parser("repair-tail", help="链的最后一行没写完时的恢复（增补 W18.1、事后改动 19）：半行搬到 torn/，只隔离不删除；只能在电脑上由站长运行")
    who = rt.add_mutually_exclusive_group(required=True)
    who.add_argument("--uid")
    who.add_argument("--main", action="store_true", help="主链（事后改动 19）。要同时给 --confirm 才动文件")
    rt.add_argument("--confirm", action="store_true")
    vc = sub.add_parser("view-check")
    vc.add_argument("--file", required=True, help="原始响应文本（curl -o 或网络面板的响应），不是 JS 转存的 JSON")
    a = ap.parse_args(argv)
    try:
        root = vw.ledger_dir()
    except ValueError as e:
        raise SystemExit(str(e)) from e
    if a.replay_chain:
        root = root / "replay_t052"
    chain = Chain(root)
    vchain = vw.view_chain(root)
    if a.cmd in ("freeze", "score", "act") and not a.replay_chain and tail_problem(chain.path):
        # 主链尾部坏了：停下并报告，不自动修，什么都不写，连交易日历都不读（事后改动 19 第 2 条、20.1 第 4 条）
        print(f"主链：{TAIL_BROKEN}。要站长本人处理：先看一眼，再运行 repair-tail --main --confirm（见预登记事后改动 19）。", file=sys.stderr)
        return 5
    cal = Calendar.load()
    if a.cmd == "freeze":
        return cmd_freeze(a, root, chain, cal)
    if a.cmd == "list":
        return cmd_list(a, chain)
    if a.cmd == "act":
        return cmd_act(a, chain, cal, vchain)
    if a.cmd == "void-batch":
        try:
            r = us.write_void(root, a.uid, a.batch, clock=chain.clock)
        except (us.RefusedError, ValueError) as e:
            print(f"没有作废：{e}", file=sys.stderr)
            return 2
        print(json.dumps({"seq": r["seq"], "recorded_at": r["recorded_at"], "batch_id": r["batch_id"], "chain": f"users/{a.uid}"}, ensure_ascii=False))
        print("这次作废要在预登记的事后改动里记一条（增补 W16.1 第 8 条）。", file=sys.stderr)
        return 0
    if a.cmd == "repair-tail" and a.main:
        bad = tail_problem(chain.path)
        if not a.confirm:
            print(json.dumps({"chain": "main", "tail_ok": bad is None, "would": None if bad is None else
                              "持主链的锁，先登记，再把最后一个换行符之后的字节原样搬到 torn/（只少换行符时只补一个换行符）；加 --confirm 才做"},
                             ensure_ascii=False))
            return 0 if bad is None else 5
        try:
            e = us.repair_main_tail(root, clock=chain.clock)
        except (us.RefusedError, ValueError) as err:
            print(f"没有修：{err}", file=sys.stderr)
            return 2
        print(json.dumps(e | {"chain": "main"}, ensure_ascii=False))
        print("这次恢复要在预登记的事后改动里记一条（事后改动 19 第 7 条）。", file=sys.stderr)
        return 0
    if a.cmd == "repair-tail":
        try:
            e = us.repair_tail(root, a.uid, clock=chain.clock)
            left = us.incomplete(us.user_chain(root, a.uid).read())
        except (us.RefusedError, ValueError) as err:
            print(f"没有修：{err}", file=sys.stderr)
            return 2
        print(json.dumps(e | {"chain": f"users/{a.uid}", "incomplete_batches": left}, ensure_ascii=False))
        if left:
            print("链上留着不完整的批，用 void-batch 逐个作废（增补 W16.1）。", file=sys.stderr)
        print("这次恢复要在预登记的事后改动里记一条（增补 W18.1 第 7 条）。", file=sys.stderr)
        return 0
    if a.cmd == "score":
        from quantmind.v2.decision_ledger.score import score_all
        print(json.dumps(score_all(chain, cal), ensure_ascii=False))
        return 0
    if a.cmd == "verify":
        bad = None if a.replay_chain else tail_problem(chain.path)
        rows = chain.read_complete() if bad else None             # 坏尾巴时只读完整行，不崩（事后改动 20.1）
        v, vv = chain.verify(cal), vchain.verify(cal)
        out = v | {"views": vv} | ({"tail_ok": False, "tail": bad} if bad else {})
        ok = v["ok"] and vv["ok"]
        tlog = us.read_torn_log(us.main_torn_dir(root))
        if tlog:                                   # 主链恢复过才多出这一块（事后改动 19 第 6 条）；只给次数，不拿它判对错
            out["tail_repairs"] = {"done": sum(x.get("phase") == "done" for x in tlog), "unfinished": len(us.open_repairs(tlog))}
        if us.list_uids(root):                     # 有用户链才多出这一块；没有时输出与以前逐字相同
            uu = us.verify_all(root, cal, main_rows=chain.read() if rows is None else rows, view_rows=vchain.read())
            out["users"] = uu
            ok = ok and all(x["ok"] for x in uu.values())        # 任何一条链失败都是 4（增补 W5）
        print(json.dumps(out, ensure_ascii=False))
        p = root / "status.json"
        if p.exists():
            st = json.loads(p.read_text(encoding="utf-8"))
            write_status(root, chain, cal, st["decision_date"], v | {"ok": ok}, rows=rows, tail=bad)
        if bad:
            print(f"主链：{TAIL_BROKEN}。status.json 已如实写成尾部损坏；要站长本人处理（见预登记事后改动 19、20）。", file=sys.stderr)
            return 5
        return 0 if ok else 4
    if a.cmd == "report":
        # 不看开关，只看 users/ 在不在：开关管往哪里写，报告管都读出来（增补 W17.6）
        res = metrics_with_users(chain.read(), vchain.read(), cal, root, include_backfilled=a.include_backfilled) | {"views": vw.summary(vchain.read(), cal)}
        d = root / "reports"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"metrics_{datetime.now(CST).strftime('%Y%m%dT%H%M%S%f')}.json"
        p.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(res["counts"], ensure_ascii=False))
        print(p)
        return 0
    if a.cmd == "replay":
        from quantmind.v2.decision_ledger.replay import run
        d = root / "replay_t052"
        res = run(d, cal=cal)
        p = d / f"result_{datetime.now(CST).strftime('%Y%m%dT%H%M%S%f')}.json"
        p.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({k: res[k] for k in ("n_items", "n_items_fills", "n_items_flags", "all_backfilled", "chain_verify", "forward_check", "user_action", "score_run")}, ensure_ascii=False))
        print(p)
        return 0 if res["chain_verify"]["ok"] else 4
    if a.cmd == "views":
        print(json.dumps(vw.summary(vchain.read(), cal), ensure_ascii=False))
        return 0
    if a.cmd == "view-check":
        payload = json.loads(Path(a.file).read_text(encoding="utf-8"))
        try:
            res = vw.check_page(vchain.read(), payload)
        except (OSError, ValueError) as e:
            print(f"读不了盐文件（{type(e).__name__}）：没有盐就验证不了旧事件，这里不会新建", file=sys.stderr)
            return 2
        print(json.dumps(res, ensure_ascii=False))
        if not res["matches"]:
            print("链上没有这个版本。要用原始响应文本，JS 转存的 JSON 对不上", file=sys.stderr)
        return 0 if res["matches"] else 1
    if a.cmd == "status":
        p = root / "status.json"
        print(p.read_text(encoding="utf-8") if p.exists() else "还没有运行记录")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
