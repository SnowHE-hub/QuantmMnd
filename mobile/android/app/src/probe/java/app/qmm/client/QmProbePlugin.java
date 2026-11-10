package app.qmm.client;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;
import android.webkit.WebView;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.cert.Certificate;
import java.security.cert.X509Certificate;

import javax.net.ssl.HttpsURLConnection;

/**
 * 装机验证插件，只存在于测试应用里。四件事：
 *   1. 读系统 WebView 的包名和版本；
 *   2. 读生物识别等级（BIOMETRIC_STRONG 是否可用）；
 *   3. 用原生 HTTPS 连构建时写死的测试主机，验证私有 CA 是否被信任、别的 CA 是否被拒；
 *   4. 用系统闹钟每隔一段时间在后台记一行，用来看后台任务能否过夜。
 * 它连不了别的主机：主机和端口来自 BuildConfig，调用方只能选"该通过的端口"或"该被拒的端口"。
 */
@CapacitorPlugin(name = "QmProbe")
public class QmProbePlugin extends Plugin {

    static final String TAG = "QMPROBE";

    @PluginMethod
    public void info(PluginCall call) {
        Context ctx = getContext();
        JSObject ret = new JSObject();
        ret.put("host", BuildConfig.PROBE_HOST);
        ret.put("port", BuildConfig.PROBE_PORT);
        ret.put("badPort", BuildConfig.PROBE_BAD_PORT);
        ret.put("sdkInt", Build.VERSION.SDK_INT);
        ret.put("release", Build.VERSION.RELEASE);
        ret.put("manufacturer", Build.MANUFACTURER);
        ret.put("model", Build.MODEL);

        JSObject wv = new JSObject();
        try {
            PackageInfo pi = Build.VERSION.SDK_INT >= 26 ? WebView.getCurrentWebViewPackage() : null;
            if (pi != null) {
                wv.put("package", pi.packageName);
                wv.put("version", pi.versionName);
            } else {
                wv.put("package", JSObject.NULL);
                wv.put("version", JSObject.NULL);
            }
        } catch (Throwable t) {
            wv.put("error", t.getClass().getSimpleName());
        }
        ret.put("webview", wv);

        ret.put("biometric", biometricInfo(ctx));

        PowerManager pm = (PowerManager) ctx.getSystemService(Context.POWER_SERVICE);
        ret.put("ignoringBatteryOptimizations", pm != null && pm.isIgnoringBatteryOptimizations(ctx.getPackageName()));
        call.resolve(ret);
    }

    private static String biometricCode(int code) {
        switch (code) {
            case 0:
                return "SUCCESS";
            case 1:
                return "ERROR_HW_UNAVAILABLE";
            case 11:
                return "ERROR_NONE_ENROLLED";
            case 12:
                return "ERROR_NO_HARDWARE";
            case 15:
                return "ERROR_SECURITY_UPDATE_REQUIRED";
            default:
                return "CODE_" + code;
        }
    }

    private JSObject biometricInfo(Context ctx) {
        JSObject b = new JSObject();
        PackageManager pm = ctx.getPackageManager();
        b.put("featureFingerprint", pm.hasSystemFeature(PackageManager.FEATURE_FINGERPRINT));
        if (Build.VERSION.SDK_INT >= 29) {
            b.put("featureFace", pm.hasSystemFeature(PackageManager.FEATURE_FACE));
        }
        try {
            if (Build.VERSION.SDK_INT >= 30) {
                android.hardware.biometrics.BiometricManager bm =
                        ctx.getSystemService(android.hardware.biometrics.BiometricManager.class);
                // 15 = BIOMETRIC_STRONG（Class 3），255 = BIOMETRIC_WEAK（Class 2 及以上）
                b.put("strong", biometricCode(bm.canAuthenticate(15)));
                b.put("weak", biometricCode(bm.canAuthenticate(255)));
            } else if (Build.VERSION.SDK_INT >= 29) {
                android.hardware.biometrics.BiometricManager bm =
                        ctx.getSystemService(android.hardware.biometrics.BiometricManager.class);
                b.put("any", biometricCode(bm.canAuthenticate()));
                b.put("note", "API 29 分不出强弱等级");
            } else {
                b.put("note", "API 低于 29，系统不提供这个查询");
            }
        } catch (Throwable t) {
            b.put("error", t.getClass().getSimpleName());
        }
        return b;
    }

    /** which = "good" 连该通过的端口；"bad" 连证书由别的 CA 签发的端口，应当握手失败。 */
    @PluginMethod
    public void nativeGet(final PluginCall call) {
        final String which = call.getString("which", "good");
        final int port = "bad".equals(which) ? BuildConfig.PROBE_BAD_PORT : BuildConfig.PROBE_PORT;
        final String url = "https://" + BuildConfig.PROBE_HOST + ":" + port + "/qm-probe";
        new Thread(() -> {
            JSObject ret = new JSObject();
            ret.put("url", url);
            HttpsURLConnection conn = null;
            try {
                conn = (HttpsURLConnection) new URL(url).openConnection();
                conn.setConnectTimeout(8000);
                conn.setReadTimeout(8000);
                conn.setUseCaches(false);
                int status = conn.getResponseCode();
                ret.put("ok", true);
                ret.put("status", status);
                ret.put("cipher", conn.getCipherSuite());
                Certificate[] chain = conn.getServerCertificates();
                if (chain.length > 0 && chain[0] instanceof X509Certificate) {
                    X509Certificate leaf = (X509Certificate) chain[0];
                    ret.put("subject", leaf.getSubjectX500Principal().getName());
                    ret.put("issuer", leaf.getIssuerX500Principal().getName());
                }
                try (InputStream in = conn.getInputStream()) {
                    byte[] buf = new byte[512];
                    int n = in.read(buf);
                    ret.put("body", n > 0 ? new String(buf, 0, n, StandardCharsets.UTF_8) : "");
                }
            } catch (Throwable t) {
                ret.put("ok", false);
                ret.put("error", t.getClass().getName());
                ret.put("message", String.valueOf(t.getMessage()));
            } finally {
                if (conn != null) conn.disconnect();
            }
            call.resolve(ret);
        }).start();
    }

    /** 把验证结果写进系统日志，供电脑上的脚本用 adb logcat 读出。内容只有验证结果，没有任何业务数据。 */
    @PluginMethod
    public void report(PluginCall call) {
        String text = call.getString("text", "");
        for (int i = 0; i < text.length(); i += 3000) {
            Log.i(TAG, text.substring(i, Math.min(text.length(), i + 3000)));
        }
        call.resolve();
    }

    static File overnightFile(Context ctx) {
        return new File(ctx.getFilesDir(), "overnight_probe.log");
    }

    static void scheduleNext(Context ctx, long delayMs) {
        AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        Intent i = new Intent(ctx, OvernightReceiver.class).setAction(OvernightReceiver.ACTION);
        PendingIntent pi = PendingIntent.getBroadcast(ctx, 1, i, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        // 不精确但允许在待机时触发的闹钟：不需要"精确闹钟"这项特殊权限。
        am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + delayMs, pi);
    }

    /** 开始过夜测试：intervalMin 分钟记一行（最短 1，默认 15）。 */
    @PluginMethod
    public void overnightStart(PluginCall call) {
        Context ctx = getContext();
        int interval = Math.max(1, call.getInt("intervalMin", 15));
        ctx.getSharedPreferences("probe", Context.MODE_PRIVATE).edit()
                .putBoolean("overnight_on", true).putInt("overnight_interval", interval).apply();
        OvernightReceiver.append(ctx, "start interval_min=" + interval);
        scheduleNext(ctx, interval * 60_000L);
        call.resolve();
    }

    @PluginMethod
    public void overnightStop(PluginCall call) {
        Context ctx = getContext();
        ctx.getSharedPreferences("probe", Context.MODE_PRIVATE).edit().putBoolean("overnight_on", false).apply();
        AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        Intent i = new Intent(ctx, OvernightReceiver.class).setAction(OvernightReceiver.ACTION);
        am.cancel(PendingIntent.getBroadcast(ctx, 1, i, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE));
        OvernightReceiver.append(ctx, "stop");
        call.resolve();
    }

    @PluginMethod
    public void overnightLog(PluginCall call) {
        JSArray lines = new JSArray();
        File f = overnightFile(getContext());
        if (f.isFile()) {
            try (BufferedReader r = new BufferedReader(new InputStreamReader(new FileInputStream(f), StandardCharsets.UTF_8))) {
                String line;
                while ((line = r.readLine()) != null) lines.put(line);
            } catch (Throwable t) {
                lines.put("read_error " + t.getClass().getSimpleName());
            }
        }
        JSObject ret = new JSObject();
        ret.put("lines", lines);
        call.resolve(ret);
    }

    @PluginMethod
    public void overnightClear(PluginCall call) {
        overnightFile(getContext()).delete();
        call.resolve();
    }
}
