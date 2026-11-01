"""Judge P6.3-U8 N1：U8 − U8-noMTP 逐案 verified_share 差的分布（描述，不改判定）。"""
import json

import numpy as np

E = "/home/lenovo/c3_scratch/u8/eval/"
a = {json.loads(x)["case_id"]: json.loads(x) for x in open(E + "t054_U8_holdout7/results.jsonl")}
b = {json.loads(x)["case_id"]: json.loads(x) for x in open(E + "t054_U8noMTP_holdout7/results.jsonl")}
d = np.array([a[k]["verified_share"] - b[k]["verified_share"] for k in sorted(a)])
print("n", len(d), "min %.3f max %.3f" % (d.min(), d.max()), "zero", int((np.abs(d) < 1e-9).sum()),
      "|d|>=0.1", int((np.abs(d) >= 0.1).sum()), "|d|>=0.2", int((np.abs(d) >= 0.2).sum()),
      "sd %.3f" % d.std(ddof=1), "mean %.4f" % d.mean())
