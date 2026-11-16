package app.qmm.client;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;

import java.util.TimeZone;

/**
 * 本地提醒的闹钟接收器。进程被杀掉之后，系统到点仍会把它叫起来。
 * 它不联网，不读快照、密钥或任何个人内容；只读 qm_alarm 这份设置（两个钟点、两份日期名单、同步时刻、待决定条数），
 * 提醒的通知写条数，死人开关是固定文案。判断规则在 QmAlarmLogic 里。
 *
 * 用的是不精确闹钟（setAndAllowWhileIdle）：不需要"精确闹钟"权限，代价是系统省电时可能晚几分钟到十几分钟。
 */
public class QmAlarmReceiver extends BroadcastReceiver {

    static final String ACTION = "app.qmm.client.QM_ALARM";
    static final String PREFS = "qm_alarm";
    static final String CHANNEL = "qm_status";
    static final String K_ENABLED = "enabled";
    static final String K_DATES = "dates";
    /** D15：补提醒的日子，每项 "日子:应到日" */
    static final String K_FOLLOWUPS = "followups";
    static final String K_LAST_FRESH = "last_fresh_ms";
    /** C11：今天的待决定条数和数它的时刻 */
    static final String K_PENDING = "pending_n";
    static final String K_PENDING_AT = "pending_ms";

    static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static PendingIntent pending(Context ctx, String kind) {
        Intent i = new Intent(ctx, QmAlarmReceiver.class).setAction(ACTION).putExtra("kind", kind);
        int code = QmAlarmLogic.KIND_DEADMAN.equals(kind) ? 2 : 1;
        return PendingIntent.getBroadcast(ctx, code, i, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    /** 按现在的设置把两个闹钟重新排一遍。设置关了或钟点没设，就取消。 */
    static void arm(Context ctx) {
        AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        SharedPreferences sp = prefs(ctx);
        boolean on = sp.getBoolean(K_ENABLED, false);
        long now = System.currentTimeMillis();
        for (String kind : new String[] {QmAlarmLogic.KIND_REMINDER, QmAlarmLogic.KIND_DEADMAN}) {
            PendingIntent pi = pending(ctx, kind);
            am.cancel(pi);
            int minute = sp.getInt("minute_" + kind, -1);
            if (!on || minute < 0) continue;
            long at = QmAlarmLogic.nextTrigger(now, minute, TimeZone.getDefault());
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pi);
            } else {
                am.set(AlarmManager.RTC_WAKEUP, at, pi);
            }
        }
    }

    static boolean notificationsAllowed(Context ctx) {
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return false;
        return Build.VERSION.SDK_INT < Build.VERSION_CODES.N || nm.areNotificationsEnabled();
    }

    /** 发一条通知（提醒写条数，死人开关是固定的一句）。点它只是打开应用。返回有没有发出去。 */
    static boolean post(Context ctx, String kind, int pending) {
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null || !notificationsAllowed(ctx)) return false;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            nm.createNotificationChannel(new NotificationChannel(CHANNEL, "状态提醒", NotificationManager.IMPORTANCE_DEFAULT));
        }
        Intent open = new Intent(ctx, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent tap = PendingIntent.getActivity(ctx, 0, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O ? new Notification.Builder(ctx, CHANNEL) : new Notification.Builder(ctx);
        // C11.1：锁屏上只显示公开版本（"QuantMind：有待决定事项"，不带条数）；解锁之后才看到条数
        Notification.Builder pub = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O ? new Notification.Builder(ctx, CHANNEL) : new Notification.Builder(ctx);
        pub.setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle(QmAlarmLogic.TITLE)
                .setContentText(QmAlarmLogic.publicTextFor(kind));
        b.setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle(QmAlarmLogic.TITLE)
                .setContentText(QmAlarmLogic.textFor(kind, pending))
                .setContentIntent(tap)
                .setVisibility(Notification.VISIBILITY_PRIVATE)
                .setPublicVersion(pub.build())
                .setAutoCancel(true);
        try {
            nm.notify(QmAlarmLogic.KIND_DEADMAN.equals(kind) ? 2 : 1, b.build());
            return true;
        } catch (RuntimeException e) {
            return false;                                         // 通知权限被收回等：不让接收器崩掉
        }
    }

    @Override
    public void onReceive(Context ctx, Intent intent) {
        String action = intent.getAction();
        if (ACTION.equals(action)) {
            String kind = intent.getStringExtra("kind");
            if (QmAlarmLogic.KIND_REMINDER.equals(kind) || QmAlarmLogic.KIND_DEADMAN.equals(kind)) {
                SharedPreferences sp = prefs(ctx);
                long now = System.currentTimeMillis();
                TimeZone tz = TimeZone.getDefault();
                boolean on = sp.getBoolean(K_ENABLED, false);
                String dates = sp.getString(K_DATES, "");
                long fresh = sp.getLong(K_LAST_FRESH, 0L);
                String fired = sp.getString("fired_" + kind, "");
                int pending = sp.getInt(K_PENDING, -1);
                long pendingAt = sp.getLong(K_PENDING_AT, 0L);
                // 提醒：平常的那一次，或者 D15 的补提醒（周五的待决定项到下一个交易日早上还没决定完）
                boolean fire = QmAlarmLogic.KIND_REMINDER.equals(kind)
                        ? QmAlarmLogic.shouldRemind(on, now, tz, dates, fresh, fired, pending, pendingAt)
                                || QmAlarmLogic.shouldFollowUp(on, now, tz, sp.getString(K_FOLLOWUPS, ""), fresh, fired, pending, pendingAt)
                        : QmAlarmLogic.shouldNotify(on, now, tz, dates, fresh, fired);
                if (fire && post(ctx, kind, pending)) {
                    sp.edit().putString("fired_" + kind, QmAlarmLogic.localDate(now, tz)).apply();
                }
            }
        }
        // 到点之后排下一天的；开机、应用更新、改时间或时区之后重新排（这些情况下系统会丢掉或错开已有的闹钟）。
        arm(ctx);
    }
}
