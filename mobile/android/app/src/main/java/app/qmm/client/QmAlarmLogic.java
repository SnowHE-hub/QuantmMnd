package app.qmm.client;

import java.util.Calendar;
import java.util.TimeZone;

/**
 * 本地提醒的判断规则。只有纯计算，不碰安卓的任何接口，所以能在电脑上直接跑单元测试
 * （android/app/src/test/java/app/qmm/client/QmAlarmLogicTest.java）。
 *
 * 两类提醒，文案都是固定的，不带条数、代码、价格、金额（主控裁决 D2）：
 *   reminder  到点提醒打开应用；
 *   deadman   到点时今天还没有同步到当天的数据：系统可能缺席。
 * 到点时进程可能早就被系统杀掉了，网页那一层不在，所以这里只凭三样东西判断：
 *   今天是不是"应有数据的日子"、今天有没有同步到当天的数据、今天这一类是不是已经发过。
 * 实际情况等用户打开应用之后再核实。
 */
final class QmAlarmLogic {

    static final String KIND_REMINDER = "reminder";
    static final String KIND_DEADMAN = "deadman";

    /** 通知的固定文案。与 src/copy/words.ts 里的两句逐字相同（tests/reminders.test.ts 会核对）。 */
    static final String TITLE = "QuantMind";
    static final String TEXT_REMINDER = "请打开查看今日状态";
    static final String TEXT_DEADMAN = "到现在还没有同步到今天的数据，系统可能缺席。请打开查看";

    private QmAlarmLogic() {}

    static String textFor(String kind) {
        return KIND_DEADMAN.equals(kind) ? TEXT_DEADMAN : TEXT_REMINDER;
    }

    /** "07:40" 转成一天里的第几分钟；写法不对返回 -1（表示不设）。 */
    static int parseMinutes(String hhmm) {
        if (hhmm == null || !hhmm.matches("[0-2][0-9]:[0-5][0-9]")) return -1;
        int h = Integer.parseInt(hhmm.substring(0, 2));
        int m = Integer.parseInt(hhmm.substring(3, 5));
        return h > 23 ? -1 : h * 60 + m;
    }

    /** 手机本地时区里的日期，写成 yyyy-MM-dd。 */
    static String localDate(long nowMs, TimeZone tz) {
        Calendar c = Calendar.getInstance(tz);
        c.setTimeInMillis(nowMs);
        return String.format(java.util.Locale.US, "%04d-%02d-%02d", c.get(Calendar.YEAR), c.get(Calendar.MONTH) + 1, c.get(Calendar.DAY_OF_MONTH));
    }

    /** 手机本地时区里今天零点的时刻。 */
    static long startOfLocalDay(long nowMs, TimeZone tz) {
        Calendar c = Calendar.getInstance(tz);
        c.setTimeInMillis(nowMs);
        c.set(Calendar.HOUR_OF_DAY, 0);
        c.set(Calendar.MINUTE, 0);
        c.set(Calendar.SECOND, 0);
        c.set(Calendar.MILLISECOND, 0);
        return c.getTimeInMillis();
    }

    /**
     * 下一次到点的时刻：今天的这个钟点还没过就是今天，过了就是明天。
     * 用日历加一天，不是加 24 小时，夏令时切换那天也落在同一个钟点上。
     */
    static long nextTrigger(long nowMs, int minuteOfDay, TimeZone tz) {
        Calendar c = Calendar.getInstance(tz);
        c.setTimeInMillis(nowMs);
        c.set(Calendar.HOUR_OF_DAY, minuteOfDay / 60);
        c.set(Calendar.MINUTE, minuteOfDay % 60);
        c.set(Calendar.SECOND, 0);
        c.set(Calendar.MILLISECOND, 0);
        if (c.getTimeInMillis() <= nowMs) c.add(Calendar.DAY_OF_MONTH, 1);
        return c.getTimeInMillis();
    }

    /**
     * 今天是不是"应有数据的日子"。datesCsv 是应用上次同步时按交易日历算好的日期（逗号分隔，yyyy-MM-dd）。
     *   没有日历（从没同步过）：每天都算，宁可多提醒；
     *   今天在名单里：算；
     *   今天已经晚于名单里最后一天（手机很久没同步，日历用完了）：也算，这正是该提醒的时候；
     *   其余（周末、节假日）：不算。
     */
    static boolean isDue(String today, String datesCsv) {
        if (datesCsv == null || datesCsv.isEmpty()) return true;
        String last = "";
        for (String d : datesCsv.split(",")) {
            if (d.equals(today)) return true;
            if (d.compareTo(last) > 0) last = d;
        }
        return today.compareTo(last) > 0;
    }

    /**
     * 到点了，要不要发通知。
     *
     * @param lastFreshMs 上一次同步到"当天数据"的时刻；从来没有是 0
     * @param lastFired   这一类上一次发通知的本地日期；从来没有是空
     */
    static boolean shouldNotify(boolean enabled, long nowMs, TimeZone tz, String datesCsv, long lastFreshMs, String lastFired) {
        if (!enabled) return false;
        String today = localDate(nowMs, tz);
        if (today.equals(lastFired)) return false;                    // 同一件事一天只发一次
        if (!isDue(today, datesCsv)) return false;
        return lastFreshMs < startOfLocalDay(nowMs, tz);              // 今天已经同步到当天的数据：不打扰
    }
}
