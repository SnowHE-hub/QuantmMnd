"""用后端 b2 的 canonical() 和 sign() 产出固定向量。密钥当场生成，只打印公钥和签名，私钥不落地。"""
import base64
import json
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402

from quantmind.v2.mobile_gw.app import canonical, sign  # noqa: E402

key = ec.generate_private_key(ec.SECP256R1())
pub = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).decode()
cases = [
    ("GET", "/m/v1/sync/latest", "1794000000", "ab" * 12, b""),
    ("POST", "/m/v1/me/actions", "1794000123", "0123456789abcdef0123456789abcdef",
     '{"idem":"00112233445566778899aabbccddeeff","item_id":"card:2026-11-25:paper_orders","view_ref":{"ref_kind":"freeze","ref":"a1b2c3d4e5f60718"},"did":"照做","client":"0.1.0"}'.encode("utf-8")),
    ("get", "/m/v1/sync/g/2026-11-25/20261125T181200Z/me/today.json", "1794000456", "f" * 16, b""),
]
out = {"public_key": pub, "cases": []}
for method, target, ts, nonce, body in cases:
    c = canonical(method, target, ts, nonce, body)
    out["cases"].append({"method": method, "target": target, "ts": ts, "nonce": nonce, "body": body.decode("utf-8"),
                         "canonical": c.decode("utf-8"), "canonical_hex": c.hex(), "sig": sign(key, method, target, ts, nonce, body)})
print(json.dumps(out, ensure_ascii=False, indent=1))
