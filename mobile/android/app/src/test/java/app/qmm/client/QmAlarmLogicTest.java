package app.qmm.client;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.util.Calendar;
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

    @Test
    public void deadmanIsUnchanged() {
        long now = at(2026, 11, 18, 9, 0);
        assertTrue("今天还没同步到当天的数据", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, 0L, ""));
        assertFalse("今天同步到了", QmAlarmLogic.shouldNotify(true, now, SYD, DATES, at(2026, 11, 18, 7, 35), ""));
    }
}
