package app.qmm.client;

import java.util.ArrayList;
import java.util.List;

/**
 * 两个网关地址之间怎么选（C11，主控裁决 D7）。只有纯计算，在电脑上就能跑单元测试（QmNetRouteTest）。
 *
 * - 地址次序：先局域网（GW_BASE），再 Tailscale（GW_BASE_TS，可以没有）。
 * - 只有"连不上"（握手之前就失败：拒绝连接、超时、找不到主机）才换下一个地址。
 * - 证书不被信任：立刻报 tls，不换地址、不重试、不降级（换个地址就放过，等于给中间人开门）。
 * - 已经连上、发出请求之后才出的错：报 network，不换地址（请求可能已经到了网关，换地址重发没有意义）。
 */
final class QmNetRoute {

    static final String CONNECT = "connect";
    static final String TLS = "tls";
    static final String AFTER = "after";

    private QmNetRoute() {}

    /** 按次序排好的地址；第二个是空串就不要 */
    static List<String> bases(String lan, String ts) {
        List<String> out = new ArrayList<>();
        if (lan != null && !lan.isEmpty()) out.add(lan);
        if (ts != null && !ts.isEmpty() && !ts.equals(lan)) out.add(ts);
        return out;
    }

    /** 第 i 个地址出了 failure 这种错之后，下一个该试第几个；不再试返回 -1 */
    static int next(int i, int n, String failure) {
        if (!CONNECT.equals(failure)) return -1;
        return i + 1 < n ? i + 1 : -1;
    }

    /** 不是最后一个地址时，连接超时取短一点，免得在外面时每个请求都先等满局域网的超时 */
    static int connectTimeoutMs(int i, int n) {
        return i + 1 < n ? 3000 : 10000;
    }
}
