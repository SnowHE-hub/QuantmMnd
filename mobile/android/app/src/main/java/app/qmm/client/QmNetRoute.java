package app.qmm.client;

import java.util.ArrayList;
import java.util.List;

/**
 * 两个网关地址之间怎么选（C11，主控裁决 D7；C11.1 按 Judge C11 的 B-3 和 S-3、S-4 改）。只有纯计算，在电脑上就能跑单元测试（QmNetRouteTest）。
 *
 * - 地址次序：先局域网（GW_BASE），再 Tailscale（GW_BASE_TS，可以没有）。"在家先走局域网"不变。
 * - 证书不被信任：立刻报 tls，不换地址、不重试、不降级（换个地址就放过，等于给中间人开门）。
 * - 握手之前就连不上（拒绝连接、超时、找不到主机、握手卡住或被复位）：换下一个地址。
 * - 已经连上、发出请求之后才出的错（多半是连接池里留着的旧连接坏了）：GET 换下一个地址再试（GET 不改任何东西）；
 *   POST 不换（请求可能已经到了网关），报 network，由上层用同一个幂等编号重发。
 * - C11.1 在外面时不再每个请求都先等满局域网的超时：
 *   ① 当前没有 Wi-Fi 或以太网：直接跳过局域网；
 *   ② 局域网（不是最后一个地址时）连接超时 800 毫秒，握手卡住的读超时 5 秒；
 *   ③ 一次同步只探一次局域网：局域网这一轮连不上，这一轮剩下的请求直接走上次连通的 Tailscale（记住上一次能连通的地址）；
 *      下一次同步开始（newRound）重新先试局域网。同步之外的请求（记录），局域网失败 10 分钟内也直接走 Tailscale。
 */
final class QmNetRoute {

    static final String CONNECT = "connect";
    static final String TLS = "tls";
    static final String AFTER = "after";

    /** 局域网失败之后，同一轮里多久内直接走 Tailscale */
    static final long LAN_RETRY_MS = 10 * 60 * 1000L;

    private QmNetRoute() {}

    /** 按次序排好的地址；第二个是空串就不要 */
    static List<String> bases(String lan, String ts) {
        List<String> out = new ArrayList<>();
        if (lan != null && !lan.isEmpty()) out.add(lan);
        if (ts != null && !ts.isEmpty() && !ts.equals(lan)) out.add(ts);
        return out;
    }

    /** 这一次按 order 试到第 k 个出了 failure 这种错之后，还试不试下一个。method 是 GET 时，连上之后的错也换地址 */
    static boolean moveOn(String failure, String method) {
        return CONNECT.equals(failure) || (AFTER.equals(failure) && "GET".equals(method));
    }

    /** 不是最后一个地址时，连接超时取短（800 毫秒），免得在外面时每个请求都先等满局域网的超时 */
    static int connectTimeoutMs(int i, int n) {
        return i + 1 < n ? 800 : 10000;
    }

    /** 读超时同时管着 TLS 握手：不是最后一个地址时取 5 秒，握手卡住 5 秒就换地址；最后一个地址 20 秒 */
    static int readTimeoutMs(int i, int n) {
        return i + 1 < n ? 5000 : 20000;
    }

    /** 记住的状态：上一次能连通的是第几个地址、局域网在哪一轮什么时候连不上。进程内共用，线程安全 */
    static final class State {
        private int round = 0;
        private int lanFailedRound = -1;
        private long lanFailedAt = -1;
        private int lastGood = -1;

        /** 一次同步开始：这一轮重新先试局域网（在家先走局域网） */
        synchronized void newRound() {
            round += 1;
        }

        /** 这一次按什么次序试。lanUsable 是手机现在有没有 Wi-Fi 或以太网 */
        synchronized int[] order(int n, boolean lanUsable, long now) {
            if (n <= 1) return new int[] {0};
            if (!lanUsable) return new int[] {1};
            boolean failedThisRound = lanFailedRound == round && lanFailedAt >= 0 && now - lanFailedAt < LAN_RETRY_MS;
            if (failedThisRound) return new int[] {1};
            return new int[] {0, 1};
        }

        /** 局域网（第 0 个，且后面还有地址）这一次没连上 */
        synchronized void lanFailed(long now) {
            lanFailedRound = round;
            lanFailedAt = now;
        }

        synchronized void succeeded(int i) {
            lastGood = i;
            if (i == 0) {
                lanFailedAt = -1;
                lanFailedRound = -1;
            }
        }

        /** 上一次能连通的是第几个地址；还没有连通过是 -1 */
        synchronized int lastGood() {
            return lastGood;
        }
    }
}
