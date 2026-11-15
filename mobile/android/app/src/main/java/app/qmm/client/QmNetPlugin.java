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

import java.net.URL;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

import javax.net.ssl.HttpsURLConnection;

/**
 * 原生传输层。应用只通过这里联网。
 *
 * - 只连构建时写进 BuildConfig 的网关地址：GW_BASE（局域网），以及可选的 GW_BASE_TS（Tailscale，C11 主控裁决 D7）。
 *   调用方只能给路径，给不了主机。先试局域网，连不上才试 Tailscale（规则在 QmNetRoute，发请求的步骤在 QmNetSend）。
 * - 只走 HTTPS。证书校验用系统默认的实现，不自定义信任管理器，也不关主机名校验；
 *   家里电脑的私有 CA 由 network_security_config 只对这一个主机信任（构建时生成，见 app/build.gradle）。
 * - 路径必须在 /m/v1/ 下，不带查询参数；不跟随重定向。
 * - 请求体和响应体都是原始字节（base64 过桥），不解析、不改写：同步下来的文件要拿来核对哈希。
 * - 不记任何日志。
 */
@CapacitorPlugin(name = "QmNet")
public class QmNetPlugin extends Plugin {

    private static final Pattern PATH = Pattern.compile("^/m/v1/[A-Za-z0-9._/\\-]{1,200}$");
    /** 记住上一次能连通的地址、局域网这一轮有没有连不上（进程内共用） */
    private static final QmNetRoute.State STATE = new QmNetRoute.State();
    /** 只开 https 的连接（地址在调用前已经核对过是 https://） */
    private static final QmNetSend.Opener OPENER = url -> (HttpsURLConnection) new URL(url).openConnection();

    @PluginMethod
    public void info(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("configured", !BuildConfig.GW_BASE.isEmpty());
        ret.put("base", BuildConfig.GW_BASE);
        // C11：按次序排好的全部地址（先局域网，再 Tailscale）
        com.getcapacitor.JSArray all = new com.getcapacitor.JSArray();
        for (String b : QmNetRoute.bases(BuildConfig.GW_BASE, BuildConfig.GW_BASE_TS)) all.put(b);
        ret.put("bases", all);
        // C11.1：上一次能连通的是第几个地址（自检页显示用）；还没有连通过是 -1
        ret.put("lastGood", STATE.lastGood());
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

    /**
     * C11.1：一次同步开始。这一轮重新先试局域网（在家先走局域网）；这一轮里局域网连不上一次，剩下的请求直接走 Tailscale。
     */
    @PluginMethod
    public void newRound(PluginCall call) {
        STATE.newRound();
        call.resolve();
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
        final Map<String, String> hs = new LinkedHashMap<>();
        for (Iterator<String> it = headers.keys(); it.hasNext(); ) {
            String k = it.next();
            hs.put(k, headers.getString(k));
        }
        final byte[] body = "POST".equals(method) ? (bodyB64 == null ? new byte[0] : Base64.decode(bodyB64, Base64.DEFAULT)) : null;
        final boolean lan = lanUsable();
        new Thread(() -> answer(call, QmNetSend.send(OPENER, STATE, bases, lan, System.currentTimeMillis(), method, path, hs, body))).start();
    }

    /**
     * C11：连通自检，只试第 index 个地址（0 是局域网，1 是 Tailscale），发一个不带签名、不带内容的 GET /m/v1/ping。
     * 有任何 HTTP 答复就算连上；不换地址。
     */
    @PluginMethod
    public void probe(final PluginCall call) {
        final List<String> bases = QmNetRoute.bases(BuildConfig.GW_BASE, BuildConfig.GW_BASE_TS);
        Integer index = call.getInt("index", 0);
        if (bases.isEmpty() || index == null || index < 0 || index >= bases.size() || !bases.get(index).startsWith("https://")) {
            call.reject("unconfigured");
            return;
        }
        final String base = bases.get(index);
        new Thread(() -> answer(call, QmNetSend.probe(OPENER, base))).start();
    }

    private static void answer(PluginCall call, QmNetSend.Result r) {
        if (!r.ok()) {
            call.reject(r.error);
            return;
        }
        JSObject hs = new JSObject();
        for (Map.Entry<String, String> e : r.headers.entrySet()) hs.put(e.getKey(), e.getValue());
        JSObject ret = new JSObject();
        ret.put("status", r.status);
        ret.put("headers", hs);
        ret.put("body", Base64.encodeToString(r.body, Base64.NO_WRAP));
        call.resolve(ret);
    }

    /**
     * C11.1：手机现在有没有 Wi-Fi 或以太网。没有（只有移动数据）时跳过局域网，直接走 Tailscale。
     * 开着 VPN（Tailscale）时默认网络是 VPN，所以看全部网络，不只看默认网络。查不到时当作有（不跳过，在家先走局域网）。
     */
    private boolean lanUsable() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getContext().getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null || Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true;
            for (Network n : cm.getAllNetworks()) {
                NetworkCapabilities caps = cm.getNetworkCapabilities(n);
                if (caps != null && (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))) return true;
            }
            return false;
        } catch (RuntimeException e) {
            return true;
        }
    }
}
