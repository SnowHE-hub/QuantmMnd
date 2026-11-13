package app.qmm.client;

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
 * - 只连一个地方：构建时写进 BuildConfig.GW_BASE 的网关地址。调用方只能给路径，给不了主机。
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
        call.resolve(ret);
    }

    @PluginMethod
    public void request(final PluginCall call) {
        final String method = call.getString("method", "GET");
        final String path = call.getString("path", "");
        final JSObject headers = call.getObject("headers", new JSObject());
        final String bodyB64 = call.getString("body");
        if (BuildConfig.GW_BASE.isEmpty() || !BuildConfig.GW_BASE.startsWith("https://")) {
            call.reject("unconfigured");
            return;
        }
        if (!("GET".equals(method) || "POST".equals(method)) || path == null || !PATH.matcher(path).matches() || path.contains("..")) {
            call.reject("bad_request");
            return;
        }
        new Thread(() -> {
            HttpsURLConnection conn = null;
            try {
                conn = (HttpsURLConnection) new URL(BuildConfig.GW_BASE + path).openConnection();
                conn.setRequestMethod(method);
                conn.setInstanceFollowRedirects(false);
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(20000);
                conn.setUseCaches(false);
                for (Iterator<String> it = headers.keys(); it.hasNext(); ) {
                    String k = it.next();
                    String lk = k.toLowerCase(Locale.ROOT);
                    // 只带设备签名的四个头和内容类型，别的一概不带
                    if (lk.startsWith("x-qm-") || lk.equals("content-type")) conn.setRequestProperty(k, headers.getString(k));
                }
                if ("POST".equals(method)) {
                    byte[] body = bodyB64 == null ? new byte[0] : Base64.decode(bodyB64, Base64.DEFAULT);
                    conn.setDoOutput(true);
                    conn.setFixedLengthStreamingMode(body.length);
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
                // 证书不被信任、主机名不符：如实报出来，不重试、不降级
                call.reject("tls");
            } catch (Exception e) {
                call.reject("network");
            } finally {
                if (conn != null) conn.disconnect();
            }
        }).start();
    }
}
