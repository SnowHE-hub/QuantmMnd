package app.qmm.client;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Build;
import android.util.Base64;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

import javax.net.ssl.HttpsURLConnection;

/**
 * 原生传输层。应用只通过这里联网。
 *
 * - 只连构建时写进 BuildConfig 的网关地址：GW_BASE（局域网），以及可选的 GW_BASE_TS（Tailscale，C11 主控裁决 D7）。
 *   调用方只能给路径，给不了主机。先试局域网，握手之前就连不上才试 Tailscale（规则在 QmNetRoute）。
 * - 只走 HTTPS。证书校验用系统默认的实现，不自定义信任管理器，也不关主机名校验；
 *   家里电脑的私有 CA 由 network_security_config 只对这一个主机信任（构建时生成，见 app/build.gradle）。
 * - 路径必须在 /m/v1/ 下，不带查询参数；不跟随重定向。
 * - 请求体和响应体都是原始字节（base64 过桥），不解析、不改写：同步下来的文件要拿来核对哈希。
 * - 不记任何日志。
 */
@CapacitorPlugin(name = "QmNet")
public class QmNetPlugin extends Plugin {

    private static final Pattern PATH = Pattern.compile("^/m/v1/[A-Za-z0-9._/\\-]{1,200}$");
    private static final int MAX_RESPONSE = 4 * 1024 * 1024;

    @PluginMethod
    public void info(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("configured", !BuildConfig.GW_BASE.isEmpty());
        ret.put("base", BuildConfig.GW_BASE);
        // C11：按次序排好的全部地址（先局域网，再 Tailscale）
        com.getcapacitor.JSArray all = new com.getcapacitor.JSArray();
        for (String b : QmNetRoute.bases(BuildConfig.GW_BASE, BuildConfig.GW_BASE_TS)) all.put(b);
        ret.put("bases", all);
        call.resolve(ret);
    }

    /**
     * C11：手机上有没有开着的 VPN（设置页"连通自检"用，判断 Tailscale 开没开）。
     * 只看当前默认网络带不带 VPN 这一项，不读别的网络信息。查不到时 vpn 为空。
     */
    @PluginMethod
    public void vpnStatus(PluginCall call) {
        JSObject ret = new JSObject();
        try {
            ConnectivityManager cm = (ConnectivityManager) getContext().getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null || Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
                ret.put("vpn", null);
            } else {
                Network n = cm.getActiveNetwork();
                NetworkCapabilities caps = n == null ? null : cm.getNetworkCapabilities(n);
                ret.put("vpn", caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN));
            }
        } catch (RuntimeException e) {
            ret.put("vpn", null);
        }
        call.resolve(ret);
    }

    @PluginMethod
    public void request(final PluginCall call) {
        final String method = call.getString("method", "GET");
        final String path = call.getString("path", "");
        final JSObject headers = call.getObject("headers", new JSObject());
        final String bodyB64 = call.getString("body");
        final List<String> bases = QmNetRoute.bases(BuildConfig.GW_BASE, BuildConfig.GW_BASE_TS);
        if (bases.isEmpty() || !bases.stream().allMatch(b -> b.startsWith("https://"))) {
            call.reject("unconfigured");
            return;
        }
        if (!("GET".equals(method) || "POST".equals(method)) || path == null || !PATH.matcher(path).matches() || path.contains("..")) {
            call.reject("bad_request");
            return;
        }
        new Thread(() -> send(call, bases, 0, method, path, headers, bodyB64)).start();
    }

    /**
     * C11：连通自检，只试第 index 个地址（0 是局域网，1 是 Tailscale），发一个不带签名、不带内容的 GET /m/v1/ping。
     * 有任何 HTTP 答复就算连上；不换地址。
     */
    @PluginMethod
    public void probe(final PluginCall call) {
        final List<String> bases = QmNetRoute.bases(BuildConfig.GW_BASE, BuildConfig.GW_BASE_TS);
        Integer index = call.getInt("index", 0);
        if (bases.isEmpty() || index == null || index < 0 || index >= bases.size()) {
            call.reject("unconfigured");
            return;
        }
        final List<String> one = java.util.Collections.singletonList(bases.get(index));
        new Thread(() -> send(call, one, 0, "GET", "/m/v1/ping", new JSObject(), null)).start();
    }

    /**
     * 向 bases 里第 i 个地址发请求。握手之前就连不上的，按 QmNetRoute 换下一个地址；
     * 证书不被信任立刻报 tls；连上之后出的错报 network，不换地址。
     */
    private void send(PluginCall call, List<String> bases, int i, String method, String path, JSObject headers, String bodyB64) {
        HttpsURLConnection conn = null;
        String stage = QmNetRoute.CONNECT;
        try {
            conn = (HttpsURLConnection) new URL(bases.get(i) + path).openConnection();
            conn.setRequestMethod(method);
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(QmNetRoute.connectTimeoutMs(i, bases.size()));
            conn.setReadTimeout(20000);
            conn.setUseCaches(false);
            for (Iterator<String> it = headers.keys(); it.hasNext(); ) {
                String k = it.next();
                String lk = k.toLowerCase(Locale.ROOT);
                // 只带设备签名的四个头和内容类型，别的一概不带
                if (lk.startsWith("x-qm-") || lk.equals("content-type")) conn.setRequestProperty(k, headers.getString(k));
            }
            // 发什么、发多长要在握手之前定好（连上之后再设会抛"已经连上"）
            byte[] body = null;
            if ("POST".equals(method)) {
                body = bodyB64 == null ? new byte[0] : Base64.decode(bodyB64, Base64.DEFAULT);
                conn.setDoOutput(true);
                conn.setFixedLengthStreamingMode(body.length);
            }
            conn.connect();                                       // 握手在这里：之后出的错不再换地址
            stage = QmNetRoute.AFTER;
            if (body != null) {
                try (OutputStream out = conn.getOutputStream()) {
                    out.write(body);
                }
            }
            int status = conn.getResponseCode();
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            try (InputStream in = status >= 400 ? conn.getErrorStream() : conn.getInputStream()) {
                if (in != null) {
                    byte[] chunk = new byte[8192];
                    int n;
                    while ((n = in.read(chunk)) > 0) {
                        buf.write(chunk, 0, n);
                        if (buf.size() > MAX_RESPONSE) throw new IllegalStateException("too_large");
                    }
                }
            }
            JSObject hs = new JSObject();
            for (Map.Entry<String, List<String>> e : conn.getHeaderFields().entrySet()) {
                if (e.getKey() != null && !e.getValue().isEmpty()) hs.put(e.getKey().toLowerCase(Locale.ROOT), e.getValue().get(0));
            }
            JSObject ret = new JSObject();
            ret.put("status", status);
            ret.put("headers", hs);
            ret.put("body", Base64.encodeToString(buf.toByteArray(), Base64.NO_WRAP));
            call.resolve(ret);
        } catch (javax.net.ssl.SSLException e) {
            // 证书不被信任、主机名不符：如实报出来，不重试、不降级，也不换地址
            call.reject("tls");
        } catch (Exception e) {
            int next = QmNetRoute.next(i, bases.size(), stage);
            if (conn != null) conn.disconnect();
            conn = null;
            if (next >= 0) {
                send(call, bases, next, method, path, headers, bodyB64);
            } else {
                call.reject("network");
            }
        } finally {
            if (conn != null) conn.disconnect();
        }
    }
}
