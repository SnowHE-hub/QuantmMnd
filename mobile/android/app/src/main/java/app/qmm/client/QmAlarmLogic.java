package app.qmm.client;

import java.util.Calendar;
import java.util.List;
import java.util.TimeZone;

/**
 * 本地提醒的判断规则。只有纯计算，不碰安卓的任何接口，所以能在电脑上直接跑单元测试
 * （android/app/src/test/java/app/qmm/client/QmAlarmLogicTest.java）。
 *
 * 两类提醒：
 *   reminder  只在今天有待决定的项时才发（C11，用户原话"推送只推需要行动的事"）。条数是应用同步到当天数据之后、
 *             在手机本地按今日内容数出来的（已经在手机上记下的不算），存在 qm_alarm 里；文案里写条数，
 *             本地通知不经过任何服务器。0 条、今天还没同步到当天的数据、或者条数不是今天数的，都不发。
 *             另有一次补提醒（主控裁决补充三 D15，shouldFollowUp）：周五（或节前最后一个交易日）的待决定项，
 *             到下一个交易日早上还有没决定的，再发一次，文案相同。
 *   deadman   到点时今天还没有同步到当天的数据：系统可能缺席。不变，文案固定，不带数字。
 * 到点时进程可能早就被系统杀掉了，网页那一层不在，所以这里只凭这几样判断：
 *   今天是不是"应有数据的日子"、今天有没有同步到当天的数据、今天数出来的待决定条数、今天这一类是不是已经发过。
 * 实际情况等用户打开应用之后再核实。
 */
final class QmAlarmLogic {

    static final String KIND_REMINDER = "reminder";
    static final String KIND_DEADMAN = "deadman";

    /** 通知的文案。与 src/copy/words.ts 里的逐字相同（tests/reminders.test.ts 会核对）。提醒的文案里只有一处 %d：待决定的条数 */
    static final String TITLE = "QuantMind";
    static final String TEXT_REMINDER = "今天有 %d 条待决定，请打开查看";
    static final String TEXT_DEADMAN = "到现在还没有同步到今天的数据，系统可能缺席。请打开查看";
    /** C11.1：锁屏上显示的公开版本（通知设为 VISIBILITY_PRIVATE）。提醒的公开版本不带条数 */
    static final String TEXT_PUBLIC = "有待决定事项";

    /** 两份名单的写法：应有数据的日子是 yyyy-MM-dd；补提醒的日子是 "日子:应到日"。插件收名单、接收器读名单用的是同一个 */
    static final String DATE_FORMAT = "\\d{4}-\\d{2}-\\d{2}";
    static final String FOLLOW_FORMAT = "\\d{4}-\\d{2}-\\d{2}:\\d{4}-\\d{2}-\\d{2}";
    /** 一份名单最多收这么多项（应用只给 60 个，留一倍余量） */
    static final int MAX_LIST = 120;

    private QmAlarmLogic() {}

    /** 通知的正文。提醒写条数；死人开关是固定的一句 */
    static String textFor(String kind, int pending) {
        return KIND_DEADMAN.equals(kind) ? TEXT_DEADMAN : String.format(java.util.Locale.ROOT, TEXT_REMINDER, pending);
    }

    /** 锁屏上的公开版本：提醒不带条数；死人开关本来就没有数字，照原文 */
    static String publicTextFor(String kind) {
        return KIND_DEADMAN.equals(kind) ? TEXT_DEADMAN : TEXT_PUBLIC;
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

    /**
     * 提醒（C11）：到点了，要不要发"今天有 N 条待决定"。
     * 只有这几样都成立才发：开着、今天没发过、今天是应有数据的日子、今天已经同步到当天的数据、
     * 待决定的条数是今天数的、并且大于 0。还没同步到当天的数据时不发提醒，由死人开关管。
     *
     * @param pending   应用最近一次数出来的待决定条数；没有数过是 -1
     * @param pendingMs 那次数的时刻（手机的钟）；从来没有是 0
     */
    static boolean shouldRemind(boolean enabled, long nowMs, TimeZone tz, String datesCsv, long lastFreshMs, String lastFired, int pending, long pendingMs) {
        if (!enabled) return false;
        String today = localDate(nowMs, tz);
        if (today.equals(lastFired)) return false;
        if (!isDue(today, datesCsv)) return false;
        long start = startOfLocalDay(nowMs, tz);
        if (lastFreshMs < start) return false;                        // 今天的数据还没到：不知道有几条，不发
        if (pendingMs < start) return false;                          // 条数不是今天数的
        return pending > 0;                                           // 没有待决定：不打扰
    }

    /**
     * 今天如果是"补提醒的日子"，它对应的应到日（yyyy-MM-dd）；不是就返回空串。
     * followCsv 是应用同步时算好的名单，逗号分隔，每项 "日子:应到日"，例如 "2026-11-30:2026-11-28"（周一:周六）。
     * 写法不对的项一概不认。
     */
    static String followUpAnchor(String today, String followCsv) {
        if (followCsv == null || followCsv.isEmpty()) return "";
        for (String item : followCsv.split(",")) {
            if (!item.matches(FOLLOW_FORMAT)) continue;
            if (item.substring(0, 10).equals(today)) return item.substring(11);
        }
        return "";
    }

    /** yyyy-MM-dd 这一天在手机本地时区的零点；写法不对返回 -1。 */
    static long startOfLocalDate(String ymd, TimeZone tz) {
        if (ymd == null || !ymd.matches("\\d{4}-\\d{2}-\\d{2}")) return -1L;
        Calendar c = Calendar.getInstance(tz);
        c.clear();
        c.set(Integer.parseInt(ymd.substring(0, 4)), Integer.parseInt(ymd.substring(5, 7)) - 1, Integer.parseInt(ymd.substring(8, 10)), 0, 0, 0);
        return c.getTimeInMillis();
    }

    /**
     * 补提醒（主控裁决补充三 D15）：周五（或节前最后一个交易日）的待决定项，截止在下一个交易日收盘；
     * 到下一个交易日早上还有没决定的，再发一次"今天有 N 条待决定"。文案和平常的提醒相同。
     * 只有这几样都成立才发：开着、今天这一类没发过、今天是补提醒的日子、
     * 那批数据的应到日（周六）当天或之后同步到过当天的数据、条数是应到日当天或之后数的、并且大于 0。
     * 条数是应用在手机本地数的：周末在手机上记下一条就少一条，全记完是 0，不发。
     * 手机整个周末没有同步到那批数据时不发（不知道有几条；应到日那天的死人开关已经管过）。
     *
     * @param followCsv 补提醒的名单，每项 "日子:应到日"
     */
    static boolean shouldFollowUp(boolean enabled, long nowMs, TimeZone tz, String followCsv, long lastFreshMs, String lastFired, int pending, long pendingMs) {
        if (!enabled) return false;
        String today = localDate(nowMs, tz);
        if (today.equals(lastFired)) return false;                    // 同一件事一天只发一次
        String anchor = followUpAnchor(today, followCsv);
        if (anchor.isEmpty()) return false;                           // 今天不是补提醒的日子
        long from = startOfLocalDate(anchor, tz);
        if (from < 0 || from > nowMs) return false;
        if (lastFreshMs < from) return false;                         // 那批数据没有同步到：不知道有几条
        if (pendingMs < from) return false;                           // 条数是更早数的，不是这一批的
        return pending > 0;                                           // 都决定了：不打扰
    }

    /**
     * 接收器到点时的判断（Judge 复核客户端 P3 与 D15/D16 的 P3-3：从接收器里挪出来，好在 JVM 里测行为）。
     * 提醒：平常的那一次，或者 D15 的补提醒；死人开关：只看 shouldNotify，不看补提醒的名单；别的种类不发。
     */
    static boolean shouldFire(String kind, boolean enabled, long nowMs, TimeZone tz, String datesCsv, String followCsv,
                              long lastFreshMs, String lastFired, int pending, long pendingMs) {
        if (KIND_REMINDER.equals(kind)) {
            return shouldRemind(enabled, nowMs, tz, datesCsv, lastFreshMs, lastFired, pending, pendingMs)
                    || shouldFollowUp(enabled, nowMs, tz, followCsv, lastFreshMs, lastFired, pending, pendingMs);
        }
        if (KIND_DEADMAN.equals(kind)) return shouldNotify(enabled, nowMs, tz, datesCsv, lastFreshMs, lastFired);
        return false;
    }

    /** 插件收到的"应有数据的日子"：只存 yyyy-MM-dd，别的一概不存；最多 MAX_LIST 项（按收到的位置数）。逗号连起来 */
    static String datesCsv(List<String> items) {
        return joinValid(items, DATE_FORMAT);
    }

    /** 插件收到的"补提醒的日子"（D15）：只存 "日子:应到日" 这一种写法；最多 MAX_LIST 项。逗号连起来 */
    static String followupsCsv(List<String> items) {
        return joinValid(items, FOLLOW_FORMAT);
    }

    private static String joinValid(List<String> items, String format) {
        if (items == null) return "";
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < items.size() && i < MAX_LIST; i++) {
            String d = items.get(i);
            if (d == null || !d.matches(format)) continue;
            if (sb.length() > 0) sb.append(',');
            sb.append(d);
        }
        return sb.toString();
    }
}
