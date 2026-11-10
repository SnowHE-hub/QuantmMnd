package app.qmm.client;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * 过夜测试的闹钟接收器。每次被系统叫醒就往应用私有目录里记一行时刻，再排下一次。
 * 第二天看这些行之间的间隔，就知道后台任务在这台手机上有没有被系统停掉。
 * 它不联网，不读任何数据。
 */
public class OvernightReceiver extends BroadcastReceiver {

    static final String ACTION = "app.qmm.probe.OVERNIGHT_TICK";

    static synchronized void append(Context ctx, String what) {
        String ts = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US).format(new Date());
        String line = ts + " " + what;
        try (Writer w = new OutputStreamWriter(new FileOutputStream(QmProbePlugin.overnightFile(ctx), true), StandardCharsets.UTF_8)) {
            w.write(line + "\n");
        } catch (Throwable t) {
            Log.w(QmProbePlugin.TAG, "overnight write failed " + t.getClass().getSimpleName());
        }
        Log.i(QmProbePlugin.TAG, "overnight " + line);
    }

    @Override
    public void onReceive(Context ctx, Intent intent) {
        if (!ACTION.equals(intent.getAction())) return;
        android.content.SharedPreferences sp = ctx.getSharedPreferences("probe", Context.MODE_PRIVATE);
        if (!sp.getBoolean("overnight_on", false)) return;
        append(ctx, "tick");
        QmProbePlugin.scheduleNext(ctx, sp.getInt("overnight_interval", 15) * 60_000L);
    }
}
