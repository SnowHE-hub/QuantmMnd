package app.qmm.client;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

import javax.net.ssl.SSLException;

/**
 * 发一个请求的全部步骤（C11.1 从 QmNetPlugin 里拆出来）。只用 java.net，不碰 Android，
 * 在电脑上就能对着本机起的小服务器做行为测试（QmNetSendTest）：请求方法、请求体、缓存这几样设置要在握手之前定好，
 * 挪到握手之后，JDK 和 Android 的实现都会抛"已经连上"，请求整个失败（Judge C11 的变异 C5、C6c、C6d）。
 *
 * 换不换地址、超时多长，规则在 QmNetRoute。这里不记任何日志。
 */
final class QmNetSend {

    static final int MAX_RESPONSE = 4 * 1024 * 1024;

    /** 打开一个连接。插件里是 new URL(base + path).openConnection()，只接受 https 的地址 */
    interface Opener {
        HttpURLConnection open(String url) throws IOException;
    }

    /** 一个请求的结果：有 HTTP 答复（任何状态码），或者失败（tls / network） */
    static final class Result {
        final int status;
        final Map<String, String> headers;
        final byte[] body;
        final String error;
        /** 实际答复的是第几个地址；失败时是 -1 */
        final int via;

        private Result(int status, Map<String, String> headers, byte[] body, String error, int via) {
            this.status = status;
            this.headers = headers;
            this.body = body;
            this.error = error;
            this.via = via;
        }

        static Result fail(String error) {
            return new Result(0, null, null, error, -1);
        }

        boolean ok() {
            return error == null;
        }
    }

    /** 一次尝试失败，带着失败的阶段 */
    static final class Failure extends Exception {
        final String stage;

        Failure(String stage, Throwable cause) {
            super(stage, cause);
            this.stage = stage;
        }
    }

    private QmNetSend() {}

    /**
     * 按 QmNetRoute 的规则发一个请求：先按 state 给的次序试地址；证书不被信任立刻报 tls；
     * 握手之前连不上换下一个；连上之后出错，GET 换下一个、POST 报 network。
     */
    static Result send(Opener op, QmNetRoute.State state, List<String> bases, boolean lanUsable, long now,
                       String method, String path, Map<String, String> headers, byte[] body) {
        int n = bases.size();
        int[] order = state.order(n, lanUsable, now);
        for (int k = 0; k < order.length; k++) {
            int i = order[k];
            try {
                Result r = attempt(op, bases.get(i) + path, QmNetRoute.connectTimeoutMs(i, n), QmNetRoute.readTimeoutMs(i, n), method, headers, body, i);
                state.succeeded(i);
                return r;
            } catch (Failure f) {
                if (QmNetRoute.TLS.equals(f.stage)) return Result.fail("tls");
                if (i == 0 && n > 1 && QmNetRoute.moveOn(f.stage, method)) state.lanFailed(now);
                if (!QmNetRoute.moveOn(f.stage, method) || k + 1 >= order.length) return Result.fail("network");
            }
        }
        return Result.fail("network");
    }

    /**
     * 连通自检：只试给定的这一个地址，发一个不带签名、不带内容的 GET /m/v1/ping；不换地址。
     * 有任何 HTTP 答复就算连上。
     */
    static Result probe(Opener op, String base) {
        try {
            return attempt(op, base + "/m/v1/ping", 5000, 8000, "GET", new LinkedHashMap<>(), null, 0);
        } catch (Failure f) {
            return Result.fail(QmNetRoute.TLS.equals(f.stage) ? "tls" : "network");
        }
    }

    /** 只带设备签名的几个头和内容类型，别的一概不带 */
    static Map<String, String> allowedHeaders(Map<String, String> in) {
        Map<String, String> out = new LinkedHashMap<>();
        for (Map.Entry<String, String> e : in.entrySet()) {
            String lk = e.getKey().toLowerCase(Locale.ROOT);
            if (lk.startsWith("x-qm-") || lk.equals("content-type")) out.put(e.getKey(), e.getValue());
        }
        return out;
    }

    static Result attempt(Opener op, String url, int connectMs, int readMs, String method, Map<String, String> headers, byte[] body, int via) throws Failure {
        HttpURLConnection conn = null;
        String stage = QmNetRoute.CONNECT;
        try {
            conn = op.open(url);
            // 发什么、发多长、怎么连，全部要在握手之前定好（连上之后再设会抛"已经连上"）
            conn.setRequestMethod(method);
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(connectMs);
            conn.setReadTimeout(readMs);
            conn.setUseCaches(false);
            for (Map.Entry<String, String> e : allowedHeaders(headers).entrySet()) conn.setRequestProperty(e.getKey(), e.getValue());
            byte[] out = null;
            if ("POST".equals(method)) {
                out = body == null ? new byte[0] : body;
                conn.setDoOutput(true);
                conn.setFixedLengthStreamingMode(out.length);
            }
            conn.connect();                                       // 握手在这里：之前的错换地址，之后的错看方法
            stage = QmNetRoute.AFTER;
            if (out != null) {
                try (OutputStream o = conn.getOutputStream()) {
                    o.write(out);
                }
            }
            int status = conn.getResponseCode();
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            try (InputStream in = status >= 400 ? conn.getErrorStream() : conn.getInputStream()) {
                if (in != null) {
                    byte[] chunk = new byte[8192];
                    int r;
                    while ((r = in.read(chunk)) > 0) {
                        buf.write(chunk, 0, r);
                        if (buf.size() > MAX_RESPONSE) throw new IOException("too_large");
                    }
                }
            }
            Map<String, String> hs = new LinkedHashMap<>();
            for (Map.Entry<String, List<String>> e : conn.getHeaderFields().entrySet()) {
                if (e.getKey() != null && e.getValue() != null && !e.getValue().isEmpty()) hs.put(e.getKey().toLowerCase(Locale.ROOT), e.getValue().get(0));
            }
            return new Result(status, hs, buf.toByteArray(), null, via);
        } catch (SSLException e) {
            // 握手时的证书不被信任、主机名不符：如实报 tls，不换地址。握手之后的 TLS 层错误（连接被复位）按连上之后的错算
            throw new Failure(QmNetRoute.CONNECT.equals(stage) ? QmNetRoute.TLS : QmNetRoute.AFTER, e);
        } catch (IOException | RuntimeException e) {
            throw new Failure(stage, e);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }
}
