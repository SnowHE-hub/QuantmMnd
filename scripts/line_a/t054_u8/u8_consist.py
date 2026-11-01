"""U8 逐案输出一致率：两个 eval 目录（同一案例集）之间.

- 首轮调用一致：每个 case_id 的首轮调用（mode=single, step=0）content_sha256 相同；
- 最终输出一致：run json 的 output（结构化后的声明）按规范 JSON 比较相同；
- 另报首轮输出 token 数之差的分布。
用法：python u8_consist.py <dirA> <dirB>
"""
import json
import sys


def case_ids(d):
    """(ticker, as_of) → case_id（ledger 的 meta 里没有 case_id）；一对多时报错，不静默合并（Judge P6.3-U8 N5）。"""
    m = {}
    for x in open(d + "/results.jsonl"):
        r = json.loads(x)
        k = (r["ticker"], r["as_of"].replace("-", ""))
        if k in m:
            raise SystemExit(f"{d}: (ticker, as_of) {k} maps to more than one case_id")
        m[k] = r["case_id"]
    return m


def first_calls(d):
    """按 case_id 去重：每个案例取首轮（mode=single, step=0）那次调用。"""
    cid = case_ids(d)
    out = {}
    for x in open(d + "/llm_ledger.jsonl"):
        if not x.strip():
            continue
        r = json.loads(x)
        m = r.get("meta") or {}
        if m.get("mode") == "single" and m.get("step") == 0:
            out.setdefault(cid[(m["ticker"], m["as_of"])], r)
    return out


def finals(d):
    out = {}
    for x in open(d + "/results.jsonl"):
        r = json.loads(x)
        o = None
        if r.get("path"):
            o = json.load(open(r["path"])).get("output")
        out[r["case_id"]] = (r["ticker"], r["as_of"].replace("-", ""), json.dumps(o, sort_keys=True, ensure_ascii=False))
    return out


A, B = sys.argv[1], sys.argv[2]
fa, fb = first_calls(A), first_calls(B)
keys = sorted(set(fa) & set(fb))
same_first = [k for k in keys if fa[k].get("content_sha256") == fb[k].get("content_sha256")]
dtok = [fb[k]["usage"]["completion_tokens"] - fa[k]["usage"]["completion_tokens"] for k in keys]
ga, gb = finals(A), finals(B)
ck = sorted(set(ga) & set(gb))
same_final = [c for c in ck if ga[c][2] == gb[c][2]]
print(json.dumps({"first_call_pairs": len(keys), "first_call_identical": len(same_first),
                  "first_call_identical_rate": len(same_first) / max(1, len(keys)),
                  "first_call_token_diff_zero": sum(1 for t in dtok if t == 0),
                  "first_call_token_diff_abs_median": sorted(abs(t) for t in dtok)[len(dtok) // 2] if dtok else None,
                  "final_pairs": len(ck), "final_identical": len(same_final),
                  "final_identical_rate": len(same_final) / max(1, len(ck))}, indent=1))
