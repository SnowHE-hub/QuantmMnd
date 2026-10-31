"""U7：低内存地运行 llama.cpp-prism 的 convert_hf_to_gguf.py（不改 prism 源码，只在本进程里打一个补丁）.

问题：转换器把 bf16 张量先升成 fp32 再量化。2B 的词嵌入（与输出层共享）248320×2048 = 5.1 亿个数，fp32 就是 2 GB，
加上输出和运行时，第一次在 3 GB 上限下被 OOM 杀掉（rc 137）。
补丁：元素数 ≥ 1 亿的 bf16 张量（只有词嵌入）先转成 fp16 再交给转换器（fp16 不会被再升到 fp32；
Q8_0 按 16 行一组在组内升 fp32 量化）。bf16 → fp16 在 fp16 的正规数范围内是精确的（fp16 尾数位更多）；
只有 |x| < 6.1e-5 的值变成次正规数、丢一点精度，而 Q8_0 的步长是块内最大值 / 127，远大于这点误差。
用法：python conv_lowmem.py <convert_hf_to_gguf.py 的参数...>
"""
import runpy
import sys

LC = "/mnt/d/LocalLLM/src/llama.cpp-prism"
sys.path.insert(0, LC)
sys.path.insert(0, LC + "/gguf-py")

import torch  # noqa: E402
from conversion import base  # noqa: E402

_orig = base.ModelBase.get_tensors
CAST = []


def get_tensors(self):
    for name, t in _orig(self):
        n = 1
        for d in t.shape:
            n *= d
        if t.dtype == torch.bfloat16 and n >= 100_000_000:
            CAST.append((name, tuple(t.shape)))
            print(f"[u7] {name} {tuple(t.shape)} bf16 -> f16 before conversion", flush=True)
            t = t.to(torch.float16)
        yield name, t


base.ModelBase.get_tensors = get_tensors
sys.argv = [LC + "/convert_hf_to_gguf.py", *sys.argv[1:]]
runpy.run_path(sys.argv[0], run_name="__main__")
print("[u7] cast:", CAST, flush=True)
