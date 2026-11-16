package app.qmm.client;

import android.Manifest;
import android.content.SharedPreferences;
import android.os.Build;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;

import org.json.JSONException;

import java.util.TimeZone;

/**
 * 本地提醒的设置入口。网页一侧只做四件事：存设置、报告"刚同步到当天的数据"、查状态、清空。
 * 到点发通知的是 QmAlarmReceiver，那时网页不在。
 *
 * 存的东西（SharedPreferences qm_alarm，随应用数据一起不进备份）：开关、两个钟点、两份日期名单（应有数据的日子、补提醒的日子）、
 * 上次同步到当天数据的时刻、每类上次发通知的日期。没有任何快照内容、条数、代码或金额。
 */
@CapacitorPlugin(
        name = "QmAlarm",
        permissions = {@Permission(alias = "notifications", strings = {Manifest.permission.POST_NOTIFICATIONS})})
public class QmAlarmPlugin extends Plugin {

    private static final int MAX_DATES = 120;

    @PluginMethod
    public void configure(PluginCall call) {
        int reminder = QmAlarmLogic.parseMinutes(call.getString("reminder"));
        int deadman = QmAlarmLogic.parseMinutes(call.getString("deadman"));
        SharedPreferences.Editor e = QmAlarmReceiver.prefs(getContext()).edit()
                .putBoolean(QmAlarmReceiver.K_ENABLED, Boolean.TRUE.equals(call.getBoolean("enabled", false)))
                .putInt("minute_" + QmAlarmLogic.KIND_REMINDER, reminder)
                .putInt("minute_" + QmAlarmLogic.KIND_DEADMAN, deadman);
        JSArray dates = call.getArray("dates");
        if (dates != null) {
            StringBuilder sb = new StringBuilder();
            try {
                for (int i = 0; i < dates.length() && i < MAX_DATES; i++) {
                    String d = dates.getString(i);
                    if (d == null || !d.matches("\\d{4}-\\d{2}-\\d{2}")) continue;      // 只收日期，别的一概不存
                    if (sb.length() > 0) sb.append(',');
                    sb.append(d);
                }
            } catch (JSONException ex) {
                call.reject("dates 的写法不对");
                return;
            }
            e.putString(QmAlarmReceiver.K_DATES, sb.toString());
        }
        // D15：补提醒的日子，每项 "日子:应到日"。不给就保留原来的
        JSArray follow = call.getArray("followups");
        if (follow != null) {
            StringBuilder sb = new StringBuilder();
            try {
                for (int i = 0; i < follow.length() && i < MAX_DATES; i++) {
                    String d = follow.getString(i);
                    if (d == null || !d.matches("\\d{4}-\\d{2}-\\d{2}:\\d{4}-\\d{2}-\\d{2}")) continue;   // 只收这一种写法
                    if (sb.length() > 0) sb.append(',');
                    sb.append(d);
                }
            } catch (JSONException ex) {
                call.reject("followups 的写法不对");
                return;
            }
            e.putString(QmAlarmReceiver.K_FOLLOWUPS, sb.toString());
        }
        e.apply();
        QmAlarmReceiver.arm(getContext());
        call.resolve(statusObject());
    }

    /** 应用刚同步成功，并且拿到的就是当天应有的数据。时刻用手机自己的钟。 */
    @PluginMethod
    public void noteFresh(PluginCall call) {
        QmAlarmReceiver.prefs(getContext()).edit().putLong(QmAlarmReceiver.K_LAST_FRESH, System.currentTimeMillis()).apply();
        call.resolve();
    }

    /**
     * C11：应用在本地数出来的今天待决定条数（同步到当天的数据之后、以及在手机上记下一条之后）。
     * 只存一个整数和数它的时刻，不存任何卡片内容。
     */
    @PluginMethod
    public void notePending(PluginCall call) {
        Integer n = call.getInt("n");
        if (n == null || n < 0 || n > 999) {
            call.reject("n 要是 0 到 999 的整数");
            return;
        }
        QmAlarmReceiver.prefs(getContext()).edit()
                .putInt(QmAlarmReceiver.K_PENDING, n)
                .putLong(QmAlarmReceiver.K_PENDING_AT, System.currentTimeMillis())
                .apply();
        call.resolve();
    }

    @PluginMethod
    public void status(PluginCall call) {
        call.resolve(statusObject());
    }

    /** 取消闹钟，清掉全部设置。本机清空或设备被吊销时调用。 */
    @PluginMethod
    public void clear(PluginCall call) {
        QmAlarmReceiver.prefs(getContext()).edit().clear().apply();
        QmAlarmReceiver.arm(getContext());
        call.resolve();
    }

    /** 安卓 13 起发通知要用户点头。只在用户自己在设置页里点了"允许通知"时才问。 */
    @PluginMethod
    public void requestPermission(PluginCall call) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU || getPermissionState("notifications") == PermissionState.GRANTED) {
            call.resolve(statusObject());
            return;
        }
        requestPermissionForAlias("notifications", call, "permissionDone");
    }

    @PermissionCallback
    private void permissionDone(PluginCall call) {
        call.resolve(statusObject());
    }

    private JSObject statusObject() {
        SharedPreferences sp = QmAlarmReceiver.prefs(getContext());
        JSObject o = new JSObject();
        o.put("enabled", sp.getBoolean(QmAlarmReceiver.K_ENABLED, false));
        o.put("reminderMinute", sp.getInt("minute_" + QmAlarmLogic.KIND_REMINDER, -1));
        o.put("deadmanMinute", sp.getInt("minute_" + QmAlarmLogic.KIND_DEADMAN, -1));
        o.put("notificationsAllowed", QmAlarmReceiver.notificationsAllowed(getContext()));
        o.put("lastFreshMs", sp.getLong(QmAlarmReceiver.K_LAST_FRESH, 0L));
        o.put("pending", sp.getInt(QmAlarmReceiver.K_PENDING, -1));
        o.put("pendingMs", sp.getLong(QmAlarmReceiver.K_PENDING_AT, 0L));
        o.put("firedReminder", sp.getString("fired_" + QmAlarmLogic.KIND_REMINDER, ""));
        o.put("firedDeadman", sp.getString("fired_" + QmAlarmLogic.KIND_DEADMAN, ""));
        o.put("nDates", sp.getString(QmAlarmReceiver.K_DATES, "").isEmpty() ? 0 : sp.getString(QmAlarmReceiver.K_DATES, "").split(",").length);
        o.put("nFollowups", sp.getString(QmAlarmReceiver.K_FOLLOWUPS, "").isEmpty() ? 0 : sp.getString(QmAlarmReceiver.K_FOLLOWUPS, "").split(",").length);
        o.put("zone", TimeZone.getDefault().getID());
        return o;
    }
}
