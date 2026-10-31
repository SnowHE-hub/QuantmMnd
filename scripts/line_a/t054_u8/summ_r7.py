import json

D = "/home/lenovo/c3_scratch/u8/"
for a in ("U8noMTP", "U8", "S5ctl"):
    t = open(D + f"verdict_R7_{a}.txt").read()
    d = json.loads(t[t.index("{"):])
    print("==", a, json.dumps(d["S"]))
    for k in d:
        if k.startswith("c"):
            print("  ", k, json.dumps(d[k]))
    print("  ledger", json.dumps(json.load(open(D + f"ledger_{a}.txt"))))
