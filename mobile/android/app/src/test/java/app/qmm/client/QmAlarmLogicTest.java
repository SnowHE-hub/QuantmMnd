package app.qmm.client;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Calendar;
import java.util.List;
import java.util.TimeZone;

/** 本地提醒的判断规则。在电脑上跑：gradlew :app:testClientDebugUnitTest */
public class QmAlarmLogicTest {

    private static final TimeZone SYD = TimeZone.getTimeZone("Australia/Sydney");
    private static final String DATES = "2026-11-17,2026-11-18,2026-11-19,2026-11-20,2026-11-21,2026-11-24";

    private static long at(int y, int mo, int d, int h, int mi) {
        Calendar c = Calendar.getInstance(SYD);
        c.clear();
        c.set(y, mo - 1, d, h, mi, 0);
        return c.getTimeInMillis();
    }

    @Test
    public void parseMinutes() {
        assertEquals(7 * 60 + 40, QmAlarmLogic.parseMinutes("07:40"));
        assertEquals(0, QmAlarmLogic.parseMinutes("00:00"));
        assertEquals(23 * 60 + 59, QmAlarmLogic.parseMinutes("23:59"));
        for (String bad : new String[] {null, "", "7:40", "24:00", "07:60", "0740", "07:40:00", "ab:cd"}) {
            assertEquals(String.valueOf(bad), -1, QmAlarmLogic.parseMinutes(bad));
        }
    }

    @Test
    public void localDateAndStartOfDayFollowThePhoneZone() {
        long t = at(2026, 11, 18, 0, 30);
        assertEquals("2026-11-18", QmAlarmLogic.localDate(t, SYD));
        assertEquals("2026-11-17", QmAlarmLogic.localDate(t, TimeZone.getTimeZone("UTC")));
        assertEquals(at(2026, 11, 18, 0, 0), QmAlarmLogic.startOfLocalDay(t, SYD));
    }

    @Test
    public void nextTriggerIsTodayIfStillAheadOtherwiseTomorrow() {
        assertEquals(at(2026, 11, 18, 7, 40), QmAlarmLogic.nextTrigger(at(2026, 11, 18, 7, 39), 7 * 60 + 40, SYD));
        assertEquals(at(2026, 11, 19, 7, 40), QmAlarmLogic.nextTrigger(at(2026, 11, 18, 7, 40), 7 * 60 + 40, SYD));
        assertEquals(at(2026, 11, 19, 7, 40), QmAlarmLogic.nextTrigger(at(2026, 11, 18, 22, 0), 7 * 60 + 40, SYD));
    }

    @Test
    public void nextTriggerKeepsTheWallClockAcrossDaylightSaving() {
        // 悉尼 2027-04-04 凌晨夏令时结束，那一天有 25 小时
        long before = at(2027, 4, 3, 8, 0);
        long next = QmAlarmLogic.nextTrigger(before, 7 * 60 + 40, SYD);
        assertEquals(at(2027, 4, 4, 7, 40), next);
        assertEquals(25 * 3600_000L - 20 * 60_000L, next - before);
    }

    @Test
    public void dueDays() {
        assertTrue(QmAlarmLogic.isDue("2026-11-18", DATES));
        assertFalse("周日不在名单里", QmAlarmLogic.isDue("2026-11-22", DATES));
        assertFalse("周一早上没有新数据", QmAlarmLogic.isDue("2026-11-23", DATES));
        assertFalse("早于名单", QmAlarmLogic.isDue("2026-11-01", DATES));
        assertTrue("日历用完之后每天都算", QmAlarmLogic.isDue("2026-11-25", DATES));
        assertTrue("从没同步过：每天都算", QmAlarmLogic.isDue("2026-11-22", ""));
        assertTrue(QmAlarmLogic.isDue("2026-11-22", null));
    }

    @Test
    public void notifyOnlyWhenEnabledDueNotFreshAndNotAlreadyFired() {
        long now = at(2026, 11, 18, 7, 40);
        assertTrue(QmAlarmLogic.shouldNotify(true, now, SYD, DATES, 0L, ""));
        assertFalse("开关关着", QmAlarmLogic.shouldNotify(false, now, SYD, DATES, 0L, ""));
        assertFalse("今天已经发过", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, 0L, "2026-11-18"));
        assertTrue("昨天发过不算", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, 0L, "2026-11-17"));
        assertFalse("不是应有数据的日子", QmAlarmLogic.shouldNotify(true, at(2026, 11, 22, 7, 40), SYD, DATES, 0L, ""));
    }

    @Test
    public void freshSyncTodaySilencesBothKindsButYesterdaysDoesNot() {
        long now = at(2026, 11, 18, 9, 0);
        assertFalse("今天 07:35 同步到了当天的数据", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, at(2026, 11, 18, 7, 35), ""));
        assertFalse("今天零点整", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, at(2026, 11, 18, 0, 0), ""));
        assertTrue("昨天 23:59 的同步不算今天的", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, at(2026, 11, 17, 23, 59), ""));
    }

    @Test
    public void textsOnlyTheReminderCarriesTheCount() {
        // 标题和死人开关的文案没有数字；提醒的文案只有一处 %d（条数），别的没有数字、货币、百分号
        for (String s : new String[] {QmAlarmLogic.TITLE, QmAlarmLogic.TEXT_DEADMAN}) {
            assertFalse(s, s.matches(".*[0-9¥￥%].*"));
        }
        assertFalse(QmAlarmLogic.TEXT_REMINDER.replace("%d", "").matches(".*[0-9¥￥%].*"));
        assertEquals(1, QmAlarmLogic.TEXT_REMINDER.split("%d", -1).length - 1);
        assertEquals(QmAlarmLogic.TEXT_DEADMAN, QmAlarmLogic.textFor("deadman", 3));
        assertEquals("今天有 3 条待决定，请打开查看", QmAlarmLogic.textFor("reminder", 3));
        assertEquals("今天有 12 条待决定，请打开查看", QmAlarmLogic.textFor("别的", 12));
        // C11.1：锁屏上的公开版本不带条数
        assertEquals("有待决定事项", QmAlarmLogic.publicTextFor("reminder"));
        assertFalse(QmAlarmLogic.publicTextFor("reminder").matches(".*[0-9].*"));
        assertEquals(QmAlarmLogic.TEXT_DEADMAN, QmAlarmLogic.publicTextFor("deadman"));
    }

    @Test
    public void remindOnlyWhenTodayHasPendingItems() {
        long now = at(2026, 11, 18, 7, 40);
        long fresh = at(2026, 11, 18, 7, 35);
        long counted = at(2026, 11, 18, 7, 36);
        assertTrue("今天同步到了、今天数的 3 条", QmAlarmLogic.shouldRemind(true, now, SYD, DATES, fresh, "", 3, counted));
        assertFalse("0 条：不打扰", QmAlarmLogic.shouldRemind(true, now, SYD, DATES, fresh, "", 0, counted));
        assertFalse("没数过", QmAlarmLogic.shouldRemind(true, now, SYD, DATES, fresh, "", -1, 0L));
        assertFalse("今天的数据还没到：不知道几条，不发（由死人开关管）", QmAlarmLogic.shouldRemind(true, now, SYD, DATES, at(2026, 11, 17, 23, 59), "", 3, counted));
        assertFalse("条数是昨天数的", QmAlarmLogic.shouldRemind(true, now, SYD, DATES, fresh, "", 3, at(2026, 11, 17, 22, 0)));
        assertFalse("开关关着", QmAlarmLogic.shouldRemind(false, now, SYD, DATES, fresh, "", 3, counted));
        assertFalse("今天已经发过", QmAlarmLogic.shouldRemind(true, now, SYD, DATES, fresh, "2026-11-18", 3, counted));
        assertFalse("不是应有数据的日子", QmAlarmLogic.shouldRemind(true, at(2026, 11, 22, 7, 40), SYD, DATES, at(2026, 11, 22, 7, 35), "", 3, at(2026, 11, 22, 7, 36)));
        assertTrue("零点整同步和数的也算今天", QmAlarmLogic.shouldRemind(true, now, SYD, DATES, at(2026, 11, 18, 0, 0), "", 1, at(2026, 11, 18, 0, 0)));
    }

    // ---- 主控裁决补充三 D15：周五的待决定项，下一个交易日早上还没决定完，再提醒一次
    // 2026-11-27 周五的数据 11-28 周六早上到；下一个交易日是 11-30 周一
    private static final String FOLLOW = "2026-11-23:2026-11-21,2026-11-30:2026-11-28,2026-12-07:2026-12-05";
    private static final String DATES_W = "2026-11-25,2026-11-26,2026-11-27,2026-11-28,2026-12-01,2026-12-02";

    @Test
    public void followUpAnchorReadsOnlyWellFormedItems() {
        assertEquals("2026-11-28", QmAlarmLogic.followUpAnchor("2026-11-30", FOLLOW));
        assertEquals("2026-11-21", QmAlarmLogic.followUpAnchor("2026-11-23", FOLLOW));
        assertEquals("", QmAlarmLogic.followUpAnchor("2026-12-01", FOLLOW));
        assertEquals("应到日不算补提醒的日子", "", QmAlarmLogic.followUpAnchor("2026-11-28", FOLLOW));
        assertEquals("", QmAlarmLogic.followUpAnchor("2026-11-30", ""));
        assertEquals("", QmAlarmLogic.followUpAnchor("2026-11-30", null));
        for (String bad : new String[] {"2026-11-30", "2026-11-30:", "2026-11-30:28", "2026-11-30=2026-11-28", "x2026-11-30:2026-11-28", "2026-11-30:2026-11-28x", "2026-11-30:2026-11-28:2026-11-27"}) {
            assertEquals(bad, "", QmAlarmLogic.followUpAnchor("2026-11-30", bad));
        }
        assertEquals("坏的一项不影响后面好的", "2026-11-28", QmAlarmLogic.followUpAnchor("2026-11-30", "乱写,2026-11-30:2026-11-28"));
        assertEquals(at(2026, 11, 28, 0, 0), QmAlarmLogic.startOfLocalDate("2026-11-28", SYD));
        assertEquals(-1L, QmAlarmLogic.startOfLocalDate("2026-11-2x", SYD));
        assertEquals(-1L, QmAlarmLogic.startOfLocalDate(null, SYD));
    }

    @Test
    public void followUpOnTheNextTradingDayMorningWhileItemsAreStillPending() {
        long mon = at(2026, 11, 30, 7, 40);
        long freshSat = at(2026, 11, 28, 7, 35);
        long countedSat = at(2026, 11, 28, 7, 36);
        assertTrue("周六同步到了周五的数据、数出 2 条，周一早上还没决定：再提醒", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, freshSat, "", 2, countedSat));
        assertTrue("周日在手机上记了一条，剩 1 条：还是提醒", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, freshSat, "", 1, at(2026, 11, 29, 20, 0)));
        assertTrue("周一早上打开过、重新数过", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, at(2026, 11, 30, 7, 0), "", 3, at(2026, 11, 30, 7, 1)));
        assertTrue("周六零点整同步和数的也算", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, at(2026, 11, 28, 0, 0), "", 1, at(2026, 11, 28, 0, 0)));
        // 周一的平常提醒不成立（不是应有数据的日子）：发不发全看补提醒这一条
        assertFalse(QmAlarmLogic.shouldRemind(true, mon, SYD, DATES_W, freshSat, "", 2, countedSat));
    }

    @Test
    public void noFollowUpWhenDecidedOrUnknownOrNotThatDay() {
        long mon = at(2026, 11, 30, 7, 40);
        long freshSat = at(2026, 11, 28, 7, 35);
        long countedSat = at(2026, 11, 28, 7, 36);
        assertFalse("都决定了（0 条）：不打扰", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, freshSat, "", 0, at(2026, 11, 29, 20, 0)));
        assertFalse("没数过", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, freshSat, "", -1, 0L));
        assertFalse("条数是周五数的（上一批的），不是这一批", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, freshSat, "", 2, at(2026, 11, 27, 23, 59)));
        assertFalse("周六起没有同步到那批数据：不知道有几条", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, at(2026, 11, 27, 23, 59), "", 2, countedSat));
        assertFalse("从没同步过", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, 0L, "", 2, countedSat));
        assertFalse("开关关着", QmAlarmLogic.shouldFollowUp(false, mon, SYD, FOLLOW, freshSat, "", 2, countedSat));
        assertFalse("今天已经发过", QmAlarmLogic.shouldFollowUp(true, mon, SYD, FOLLOW, freshSat, "2026-11-30", 2, countedSat));
        assertFalse("没有补提醒的名单", QmAlarmLogic.shouldFollowUp(true, mon, SYD, "", freshSat, "", 2, countedSat));
        // 平常的交易日（周二）、周末当天都不是补提醒的日子
        assertFalse("周二", QmAlarmLogic.shouldFollowUp(true, at(2026, 12, 1, 7, 40), SYD, FOLLOW, freshSat, "", 2, countedSat));
        assertFalse("周日", QmAlarmLogic.shouldFollowUp(true, at(2026, 11, 29, 7, 40), SYD, FOLLOW, freshSat, "", 2, countedSat));
        assertFalse("周六（应到日当天由平常的提醒管）", QmAlarmLogic.shouldFollowUp(true, at(2026, 11, 28, 7, 40), SYD, FOLLOW, freshSat, "", 2, countedSat));
        // 名单写错（应到日在今天之后）不认
        assertFalse(QmAlarmLogic.shouldFollowUp(true, mon, SYD, "2026-11-30:2026-12-05", at(2026, 11, 30, 7, 0), "", 2, at(2026, 11, 30, 7, 1)));
        // 就算同步时刻和数的时刻也写在以后（手机的钟被拨过），应到日在今天之后的项还是不认
        assertFalse(QmAlarmLogic.shouldFollowUp(true, mon, SYD, "2026-11-30:2026-12-05", at(2026, 12, 5, 1, 0), "", 2, at(2026, 12, 5, 1, 0)));
    }

    @Test
    public void followUpDoesNotChangeTheOrdinaryReminderOrTheDeadman() {
        // 周六（应到日）：平常的提醒照发；周一：死人开关不发（不是应有数据的日子）
        assertTrue(QmAlarmLogic.shouldRemind(true, at(2026, 11, 28, 7, 40), SYD, DATES_W, at(2026, 11, 28, 7, 35), "", 2, at(2026, 11, 28, 7, 36)));
        assertFalse(QmAlarmLogic.shouldNotify(true, at(2026, 11, 30, 9, 0), SYD, DATES_W, at(2026, 11, 28, 7, 35), ""));
        // 提醒的文案只有那一句
        assertEquals("今天有 2 条待决定，请打开查看", QmAlarmLogic.textFor("reminder", 2));
    }

    @Test
    public void deadmanIsUnchanged() {
        long now = at(2026, 11, 18, 9, 0);
        assertTrue("今天还没同步到当天的数据", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, 0L, ""));
        assertFalse("今天同步到了", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, at(2026, 11, 18, 7, 35), ""));
    }

    // ---- Judge 复核客户端 P3 与 D15/D16 的 P3-3：插件收名单时的写法校验、接收器到点时的判断，在 JVM 里测行为
    @Test
    public void datesListKeepsOnlyPlainDatesAtMost120() {
        assertEquals("2026-11-28,2026-12-01", QmAlarmLogic.datesCsv(Arrays.asList("2026-11-28", "2026-12-01")));
        assertEquals("", QmAlarmLogic.datesCsv(new ArrayList<String>()));
        assertEquals("", QmAlarmLogic.datesCsv(null));
        List<String> mixed = Arrays.asList("2026-11-28", null, "", " 2026-11-29", "2026-11-29 ", "2026-1-30", "2026-11-30:2026-11-28", "２０２６-１２-０１", "2026-12-02");
        assertEquals("只收 yyyy-MM-dd，别的一概不存", "2026-11-28,2026-12-02", QmAlarmLogic.datesCsv(mixed));
        List<String> many = new ArrayList<>();
        for (int i = 0; i < 130; i++) many.add(String.format(java.util.Locale.ROOT, "2027-%02d-%02d", 1 + i / 28, 1 + i % 28));
        String csv = QmAlarmLogic.datesCsv(many);
        assertEquals("最多 120 项", 120, csv.split(",").length);
        assertTrue(csv.startsWith("2027-01-01,"));
    }

    @Test
    public void followupsListKeepsOnlyDayColonDueDayItems() {
        assertEquals("2026-11-30:2026-11-28,2026-12-07:2026-12-05", QmAlarmLogic.followupsCsv(Arrays.asList("2026-11-30:2026-11-28", "2026-12-07:2026-12-05")));
        assertEquals("", QmAlarmLogic.followupsCsv(null));
        List<String> bad = Arrays.asList("2026-11-30", "2026-11-30:", "2026-11-30:28", "2026-11-30=2026-11-28", " 2026-11-30:2026-11-28", "2026-11-30:2026-11-28 ",
                "2026-11-30:2026-11-28:2026-11-27", "2026-11-30:2026-11-28,2026-12-07:2026-12-05", "２０２６-１１-３０:２０２６-１１-２８", "", null);
        assertEquals("写法不对的一项都不存", "", QmAlarmLogic.followupsCsv(bad));
        assertEquals("坏的不影响好的", "2026-11-30:2026-11-28", QmAlarmLogic.followupsCsv(Arrays.asList("乱写", "2026-11-30:2026-11-28")));
        // 存下来的每一项，接收器那边都认得（两边是同一个写法）
        assertEquals("2026-11-28", QmAlarmLogic.followUpAnchor("2026-11-30", QmAlarmLogic.followupsCsv(Arrays.asList("x", "2026-11-30:2026-11-28"))));
        List<String> many = new ArrayList<>();
        for (int i = 0; i < 130; i++) many.add("2026-11-30:2026-11-28");
        assertEquals("最多 120 项", 120, QmAlarmLogic.followupsCsv(many).split(",").length);
    }

    @Test
    public void receiverDecisionIncludesTheFollowUpForRemindersOnly() {
        long mon = at(2026, 11, 30, 7, 40);
        long freshSat = at(2026, 11, 28, 7, 35);
        long countedSat = at(2026, 11, 28, 7, 36);
        // 周一是补提醒的日子：提醒发，死人开关不发（周一不是应有数据的日子）
        assertTrue(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_REMINDER, true, mon, SYD, DATES_W, FOLLOW, freshSat, "", 2, countedSat));
        assertFalse(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_DEADMAN, true, at(2026, 11, 30, 9, 0), SYD, DATES_W, FOLLOW, freshSat, "", 2, countedSat));
        // 补提醒的条件不满足（都决定了、没有名单、今天发过）：不发
        assertFalse(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_REMINDER, true, mon, SYD, DATES_W, FOLLOW, freshSat, "", 0, countedSat));
        assertFalse(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_REMINDER, true, mon, SYD, DATES_W, "", freshSat, "", 2, countedSat));
        assertFalse(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_REMINDER, true, mon, SYD, DATES_W, FOLLOW, freshSat, "2026-11-30", 2, countedSat));
        // 平常的应到日（周六）：提醒走 shouldRemind；死人开关走 shouldNotify
        long sat = at(2026, 11, 28, 7, 40);
        assertTrue(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_REMINDER, true, sat, SYD, DATES_W, FOLLOW, at(2026, 11, 28, 7, 35), "", 2, at(2026, 11, 28, 7, 36)));
        assertTrue(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_DEADMAN, true, at(2026, 11, 28, 9, 0), SYD, DATES_W, FOLLOW, at(2026, 11, 27, 7, 35), "", 2, countedSat));
        assertFalse(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_DEADMAN, true, at(2026, 11, 28, 9, 0), SYD, DATES_W, FOLLOW, at(2026, 11, 28, 7, 35), "", 2, countedSat));
        // 死人开关不看补提醒的名单：名单里有今天也不因此发
        assertFalse(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_DEADMAN, true, at(2026, 11, 30, 9, 0), SYD, DATES_W, "2026-11-30:2026-11-28", 0L, "", 2, countedSat));
        // 不认识的种类、关着：不发。在死人开关本来会响的时刻（应到日 09:00、还没同步到当天的数据）也不发
        assertFalse(QmAlarmLogic.shouldFire("other", true, at(2026, 11, 28, 9, 0), SYD, DATES_W, FOLLOW, at(2026, 11, 27, 7, 35), "", 2, countedSat));
        assertFalse(QmAlarmLogic.shouldFire("", true, at(2026, 11, 28, 9, 0), SYD, DATES_W, FOLLOW, at(2026, 11, 27, 7, 35), "", 2, countedSat));
        assertFalse(QmAlarmLogic.shouldFire("other", true, mon, SYD, DATES_W, FOLLOW, freshSat, "", 2, countedSat));
        assertFalse(QmAlarmLogic.shouldFire(null, true, mon, SYD, DATES_W, FOLLOW, freshSat, "", 2, countedSat));
        assertFalse(QmAlarmLogic.shouldFire(QmAlarmLogic.KIND_REMINDER, false, mon, SYD, DATES_W, FOLLOW, freshSat, "", 2, countedSat));
    }
}
