import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { DEFAULT_REMINDERS, alarmLists, dueLocalDates, followUpLocalDates, hasTodaysData, minutesToHm, settingsError, validHm } from '../src/app/reminders'
import { DEADMAN_TEXT, NOTIFY_TITLE, PUBLIC_TEXT, REMINDER_TEXT, reminderText } from '../src/copy/words'
import { EMPTY_BUNDLE } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { patchFile, withFile } from '../src/fixtures/build'
import { memoryReminders, noReminders } from '../src/native/reminders'
import { NOW_OK, P, findForbidden } from './helpers'

const ANDROID = join(__dirname, '..', 'android', 'app', 'src', 'main')
const java = (name: string) => readFileSync(join(ANDROID, 'java', 'app', 'qmm', 'client', name), 'utf8')

describe('本地提醒：设置的写法', () => {
  it('钟点只收 HH:MM', () => {
    for (const ok of ['00:00', '07:40', '23:59']) expect(validHm(ok)).toBe(true)
    for (const bad of ['7:40', '24:00', '07:60', '0740', '07:40:00', '', null, undefined]) expect(validHm(bad as string)).toBe(false)
  })

  it('分钟数和钟点互换；越界的不认', () => {
    expect(minutesToHm(460)).toBe('07:40')
    expect(minutesToHm(0)).toBe('00:00')
    expect(minutesToHm(1439)).toBe('23:59')
    for (const bad of [-1, 1440, 1.5, Number.NaN]) expect(minutesToHm(bad)).toBeNull()
  })

  it('缺省：开关是关的，提醒 07:40，死人开关 09:00', () => {
    expect(DEFAULT_REMINDERS).toEqual({ enabled: false, reminder: '07:40', deadman: '09:00' })
    expect(settingsError(DEFAULT_REMINDERS)).toBeNull()
  })

  it('死人开关要晚于提醒；写法不对的不让存；可以只设其中一个', () => {
    expect(settingsError({ enabled: true, reminder: '09:00', deadman: '09:00' })).toContain('晚于')
    expect(settingsError({ enabled: true, reminder: '09:00', deadman: '08:00' })).toContain('晚于')
    expect(settingsError({ enabled: true, reminder: '9:00', deadman: '10:00' })).toContain('提醒时刻')
    expect(settingsError({ enabled: true, reminder: '09:00', deadman: 'x' })).toContain('死人开关时刻')
    expect(settingsError({ enabled: true, reminder: null, deadman: '09:00' })).toBeNull()
    expect(settingsError({ enabled: true, reminder: '07:40', deadman: null })).toBeNull()
  })
})

describe('本地提醒：给原生薄层的日期名单', () => {
  const now = new Date(NOW_OK)

  it('每个交易日之后一天；周末之后的早上不在里面', () => {
    const d = dueLocalDates(EXAMPLE.OK, now)
    // 11-25（周三）、11-26、11-27（周五）的数据分别在 11-26、11-27、11-28 早上到
    expect(d).toEqual(expect.arrayContaining(['2026-11-26', '2026-11-27', '2026-11-28', '2026-12-01']))
    // 周日 11-29、周一 11-30 早上没有新数据
    expect(d).not.toContain('2026-11-29')
    expect(d).not.toContain('2026-11-30')
  })

  it('只给前两天起的，最多 60 个，按日期排好', () => {
    const d = dueLocalDates(EXAMPLE.OK, now)
    expect(d.length).toBe(60)
    expect(d[0] >= '2026-11-23').toBe(true)
    expect(d[0] <= '2026-11-26').toBe(true)
    expect([...d].sort()).toEqual(d)
    expect(dueLocalDates(EXAMPLE.OK, now, 5)).toHaveLength(5)
  })

  it('日历里去掉一个交易日（节假日）：它之后那天不在名单里', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/judge/calendar.json`, (doc) => {
      const data = doc.data as { days: string[] }
      data.days = data.days.filter((x) => x !== '2026-11-26')
    })
    const d = dueLocalDates(b, now)
    expect(d).not.toContain('2026-11-27')
    expect(d).toContain('2026-11-28')
  })

  it('应到规则的天数偏移跟着日历走', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/judge/calendar.json`, (doc) => {
      ;(doc.data as { due_rule: { day_offset: number } }).due_rule.day_offset = 0
    })
    const d = dueLocalDates(b, now)
    // 偏移为 0：名单就是交易日本身，周六 11-28 不在里面，周一 11-30 在
    expect(d).toContain('2026-11-25')
    expect(d).not.toContain('2026-11-28')
    expect(d).toContain('2026-11-30')
  })

  it('手机上没有日历：空名单（原生一侧按每天都提醒处理）', () => {
    expect(dueLocalDates(EMPTY_BUNDLE, now)).toEqual([])
    expect(dueLocalDates(withFile(EXAMPLE.OK, `${P}/judge/calendar.json`, null), now)).toEqual([])
  })
})

// 主控裁决补充三 D15：周五（或节前最后一个交易日）的待决定项，到下一个交易日早上还没决定完，再提醒一次
describe('D15 补提醒的日子：隔了周末或节假日之后的第一个交易日', () => {
  const now = new Date(NOW_OK)
  const weekday = (d: string) => new Date(`${d}T00:00:00Z`).getUTCDay()

  it('周五 11-27 的数据周六 11-28 到，下一个交易日是周一 11-30：名单里是 "2026-11-30:2026-11-28"', () => {
    const f = followUpLocalDates(EXAMPLE.OK, now)
    expect(f).toEqual(expect.arrayContaining(['2026-11-30:2026-11-28', '2026-12-07:2026-12-05']))
    for (const x of f) expect(x).toMatch(/^\d{4}-\d{2}-\d{2}:\d{4}-\d{2}-\d{2}$/)
  })

  it('平常的交易日（应到日就是当天）不在里面；补提醒的日子都不在"应有数据的日子"里，对应的应到日都在', () => {
    const f = followUpLocalDates(EXAMPLE.OK, now)
    const due = dueLocalDates(EXAMPLE.OK, now, 400)
    const days = f.map((x) => x.slice(0, 10))
    for (const d of ['2026-11-26', '2026-11-27', '2026-11-28', '2026-11-29', '2026-12-01', '2026-12-02']) expect([d, days.includes(d)]).toEqual([d, false])
    for (const x of f) {
      const [day, anchor] = x.split(':')
      expect([x, due.includes(day)]).toEqual([x, false])
      expect([x, due.includes(anchor) || anchor < due[0]]).toEqual([x, true])
      expect([x, anchor < day]).toEqual([x, true])
    }
    // 示例日历只有周末，没有节假日：补提醒的日子全是周一，应到日全是周六
    expect(new Set(days.map(weekday))).toEqual(new Set([1]))
    expect(new Set(f.map((x) => weekday(x.slice(11))))).toEqual(new Set([6]))
  })

  it('节假日：节前最后一个交易日的下一个交易日（不一定是周一）', () => {
    // 11-26（周四）、11-27（周五）休市：11-25 的数据 11-26 到，下一个交易日是 11-30
    const b = patchFile(EXAMPLE.OK, `${P}/judge/calendar.json`, (doc) => {
      const data = doc.data as { days: string[] }
      data.days = data.days.filter((x) => x !== '2026-11-26' && x !== '2026-11-27')
    })
    expect(followUpLocalDates(b, now)).toContain('2026-11-30:2026-11-26')
    // 12-01（周二）休市：周一 11-30 的数据 12-01 到，下一个交易日是周三 12-02
    const c = patchFile(EXAMPLE.OK, `${P}/judge/calendar.json`, (doc) => {
      const data = doc.data as { days: string[] }
      data.days = data.days.filter((x) => x !== '2026-12-01')
    })
    const f = followUpLocalDates(c, now)
    expect(f).toContain('2026-12-02:2026-12-01')
    expect(f).toContain('2026-11-30:2026-11-28')
  })

  it('只给前两天起的，最多 60 个，按日期排好；应到规则偏移为 0 时没有补提醒的日子；没有日历是空', () => {
    const f = followUpLocalDates(EXAMPLE.OK, now)
    expect(f.length).toBeGreaterThan(40)
    expect(f.length).toBeLessThanOrEqual(60)
    // 现在是 UTC 11-25，前两天起：周一 11-23 还在里面
    expect(f[0]).toBe('2026-11-23:2026-11-21')
    expect([...f].sort()).toEqual(f)
    expect(followUpLocalDates(EXAMPLE.OK, now, 3)).toHaveLength(3)
    expect(followUpLocalDates(EXAMPLE.OK, new Date('2026-12-02T06:00:00+08:00'))[0]).toBe('2026-11-30:2026-11-28')
    expect(followUpLocalDates(EXAMPLE.OK, new Date('2026-12-03T10:00:00+08:00'))[0]).toBe('2026-12-07:2026-12-05')
    const zero = patchFile(EXAMPLE.OK, `${P}/judge/calendar.json`, (doc) => {
      ;(doc.data as { due_rule: { day_offset: number } }).due_rule.day_offset = 0
    })
    expect(followUpLocalDates(zero, now)).toEqual([])
    expect(followUpLocalDates(EMPTY_BUNDLE, now)).toEqual([])
    expect(followUpLocalDates(withFile(EXAMPLE.OK, `${P}/judge/calendar.json`, null), now)).toEqual([])
  })

  it('原生一侧：提醒到点时走"平常的提醒，或者补提醒"；名单只收 "日子:应到日" 这一种写法；文案没有新增', () => {
    const dir = join(__dirname, '..', 'android', 'app', 'src', 'main', 'java', 'app', 'qmm', 'client')
    const recv = readFileSync(join(dir, 'QmAlarmReceiver.java'), 'utf8')
    // P3-3：判断在 QmAlarmLogic.shouldFire（JVM 测试核对"提醒 = 平常的或补提醒；死人开关不看补提醒的名单"）；接收器只读设置、调用它
    expect(recv).toContain('boolean fire = QmAlarmLogic.shouldFire(kind, on, now, tz, dates, sp.getString(K_FOLLOWUPS, ""), fresh, fired, pending, pendingAt);')
    expect(recv).not.toMatch(/QmAlarmLogic\.should(Remind|FollowUp|Notify)\(/)
    const plugin = readFileSync(join(dir, 'QmAlarmPlugin.java'), 'utf8')
    // 插件的写法校验在 QmAlarmLogic.datesCsv / followupsCsv（JVM 测试核对行为），插件自己不写正则
    expect(plugin).toContain('call.getArray("followups")')
    expect(plugin).toContain('e.putString(QmAlarmReceiver.K_FOLLOWUPS, QmAlarmLogic.followupsCsv(strings(follow)))')
    expect(plugin).toContain('e.putString(QmAlarmReceiver.K_DATES, QmAlarmLogic.datesCsv(strings(dates)))')
    expect(plugin).not.toContain('.matches(')
    const logic = readFileSync(join(dir, 'QmAlarmLogic.java'), 'utf8')
    // Java 里认的写法（接收器读名单、插件收名单是同一个常量），就是这边交过去的写法
    expect(logic).toContain('if (!item.matches(FOLLOW_FORMAT)) continue;')
    expect(logic).toContain('return joinValid(items, FOLLOW_FORMAT);')
    const javaRe = /static final String FOLLOW_FORMAT = "([^"]+)";/.exec(logic)![1].replace(/\\\\/g, '\\')
    const re = new RegExp(`^${javaRe}$`)
    for (const x of followUpLocalDates(EXAMPLE.OK, now)) expect([x, re.test(x)]).toEqual([x, true])
    const dateRe = new RegExp(`^${/static final String DATE_FORMAT = "([^"]+)";/.exec(logic)![1].replace(/\\\\/g, '\\')}$`)
    for (const x of dueLocalDates(EXAMPLE.OK, now)) expect([x, dateRe.test(x)]).toEqual([x, true])
    // 通知的文案还是那三句：补提醒不加新文案
    expect([...logic.matchAll(/static final String TEXT_[A-Z]+ = /g)]).toHaveLength(3)
  })
})

describe('本地提醒：今天的数据到了没有', () => {
  it('手上就是应到日的数据：到了', () => {
    expect(hasTodaysData(EXAMPLE.OK, new Date(NOW_OK))).toBe(true)
  })

  it('收盘之后数据日落后一天：没到（哪怕还没过应到时刻、页面不算陈旧）', () => {
    expect(hasTodaysData(EXAMPLE.OK, new Date('2026-11-26T19:00:00+08:00'))).toBe(false)
    expect(hasTodaysData(EXAMPLE.OK, new Date('2026-11-27T06:00:00+08:00'))).toBe(false)
  })

  it('收盘之前还是昨天那份应到：到了', () => {
    expect(hasTodaysData(EXAMPLE.OK, new Date('2026-11-26T14:59:00+08:00'))).toBe(true)
  })

  it('没有快照、没有日历：判断不了，算没到', () => {
    expect(hasTodaysData(EMPTY_BUNDLE, new Date(NOW_OK))).toBe(false)
    expect(hasTodaysData(withFile(EXAMPLE.OK, `${P}/judge/calendar.json`, null), new Date(NOW_OK))).toBe(false)
  })
})

describe('本地提醒：文案（主控裁决 D2；C11 起提醒写条数）', () => {
  const texts = [NOTIFY_TITLE, REMINDER_TEXT, DEADMAN_TEXT]

  it('原生一侧的三句与网页一侧逐字相同', () => {
    const src = java('QmAlarmLogic.java')
    const get = (name: string) => new RegExp(`static final String ${name} = "([^"]*)";`).exec(src)?.[1]
    expect(get('TITLE')).toBe(NOTIFY_TITLE)
    expect(get('TEXT_REMINDER')).toBe(REMINDER_TEXT)
    expect(get('TEXT_DEADMAN')).toBe(DEADMAN_TEXT)
    expect(get('TEXT_PUBLIC')).toBe(PUBLIC_TEXT)
    expect(PUBLIC_TEXT).not.toMatch(/[0-9０-９%％¥￥$]/)
  })

  it('标题和死人开关没有数字；提醒只有一处条数（%d），别的没有数字、百分号、货币符号；都没有禁用词', () => {
    for (const t of [NOTIFY_TITLE, DEADMAN_TEXT]) expect(t).not.toMatch(/[0-9０-９%％¥￥$]/)
    expect(REMINDER_TEXT.split('%d')).toHaveLength(2)
    expect(REMINDER_TEXT.replace('%d', '')).not.toMatch(/[0-9０-９%％¥￥$]/)
    for (const t of texts) expect(findForbidden(t)).toEqual([])
    expect(reminderText(3)).toBe('今天有 3 条待决定，请打开查看')
    expect(DEADMAN_TEXT).toContain('系统可能缺席')
  })

  it('原生接收器发通知时只用这几个常量，正文只填条数，不拼接任何别的内容', () => {
    const src = java('QmAlarmReceiver.java')
    expect(src).toContain('.setContentTitle(QmAlarmLogic.TITLE)')
    expect(src).toContain('.setContentText(QmAlarmLogic.textFor(kind, pending))')
    // 提醒走 shouldRemind（要有今天数的待决定条数）或补提醒，死人开关仍走 shouldNotify：都在 QmAlarmLogic.shouldFire 里（JVM 测试核对行为）
    expect(src).toContain('QmAlarmLogic.shouldFire(kind, on, now, tz, dates, ')
    expect(java('QmAlarmLogic.java')).toMatch(/if \(KIND_REMINDER\.equals\(kind\)\) \{\s*return shouldRemind\(/)
    expect(java('QmAlarmLogic.java')).toMatch(/if \(KIND_DEADMAN\.equals\(kind\)\) return shouldNotify\(/)
    expect(java('QmAlarmLogic.java')).toContain('String.format(java.util.Locale.ROOT, TEXT_REMINDER, pending)')
    // C11.1：正文两处——完整版（带条数）和锁屏上的公开版本（不带条数）；通知设为 VISIBILITY_PRIVATE
    expect(src.match(/setContentTitle\(/g)).toHaveLength(2)
    expect(src.match(/setContentTitle\(QmAlarmLogic\.TITLE\)/g)).toHaveLength(2)
    expect(src.match(/setContentText\(/g)).toHaveLength(2)
    expect(src).toContain('.setContentText(QmAlarmLogic.publicTextFor(kind))')
    expect(src).toContain('.setVisibility(Notification.VISIBILITY_PRIVATE)')
    expect(src).toContain('.setPublicVersion(pub.build())')
    expect(src).not.toContain('VISIBILITY_PUBLIC')
    for (const banned of ['setSubText', 'setStyle', 'setTicker', 'setNumber', 'BigTextStyle', 'InboxStyle', 'QmVault', 'QmNet', 'HttpsURLConnection', 'files/vault']) {
      expect(src).not.toContain(banned)
    }
  })
})

describe('本地提醒：权限尽量少', () => {
  const manifest = readFileSync(join(ANDROID, 'AndroidManifest.xml'), 'utf8')
  const perms = [...manifest.matchAll(/<uses-permission android:name="([^"]+)"/g)].map((m) => m[1]).sort()

  it('一共五项权限（C11 加了看网络状态，连通自检判断 VPN 开没开用）；没有精确闹钟、前台服务、忽略电池优化', () => {
    expect(perms).toEqual(['android.permission.ACCESS_NETWORK_STATE', 'android.permission.INTERNET', 'android.permission.POST_NOTIFICATIONS', 'android.permission.RECEIVE_BOOT_COMPLETED', 'android.permission.USE_BIOMETRIC'])
    const code = manifest.replace(/<!--[\s\S]*?-->/g, '')
    for (const banned of ['EXACT_ALARM', 'FOREGROUND_SERVICE', 'IGNORE_BATTERY', 'WAKE_LOCK']) expect(code).not.toContain(banned)
  })

  it('闹钟接收器不导出；用的是不精确闹钟', () => {
    expect(manifest).toMatch(/<receiver\s+android:name="\.QmAlarmReceiver"\s+android:exported="false">/)
    const src = java('QmAlarmReceiver.java').replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, '')
    expect(src).toContain('setAndAllowWhileIdle')
    expect(src).not.toMatch(/setExact|setAlarmClock/)
  })
})

describe('本地提醒：内存实现（测试用）和没有原生薄层的环境', () => {
  it('内存实现记下设置、日期名单和"数据到了"的时刻；清空之后回到关', async () => {
    let t = 1000
    const r = memoryReminders(() => t)
    expect((await r.status()).enabled).toBe(false)
    const s = await r.configure({ enabled: true, reminder: '07:40', deadman: '09:00' }, ['2026-11-26'])
    expect(s).toMatchObject({ enabled: true, reminder: '07:40', deadman: '09:00', lastFreshMs: 0 })
    expect(r.dates()).toEqual(['2026-11-26'])
    await r.configure({ enabled: true, reminder: '08:00', deadman: '09:00' })
    expect(r.dates()).toEqual(['2026-11-26'])
    t = 5000
    await r.noteFresh()
    expect((await r.status()).lastFreshMs).toBe(5000)
    await r.clear()
    expect(await r.status()).toMatchObject({ enabled: false, reminder: null, deadman: null, lastFreshMs: 0 })
    expect(r.dates()).toEqual([])
  })

  it('没有原生薄层：不可用，什么都不做', async () => {
    expect(noReminders.available).toBe(false)
    expect((await noReminders.configure({ enabled: true, reminder: '07:40', deadman: '09:00' })).enabled).toBe(false)
  })
})

describe('P3-1（Judge 复核客户端 P3 与 D15/D16）：算出空名单时不覆盖原生已有的名单', () => {
  const now = new Date(NOW_OK)
  it('应有数据的日子是空的（手上没有日历）：两份名单都不交（undefined），原生保留原来的', () => {
    expect(alarmLists([], [])).toEqual({ dates: undefined, followups: undefined })
    expect(alarmLists([], ['2026-11-30:2026-11-28'])).toEqual({ dates: undefined, followups: undefined })
    expect(alarmLists(dueLocalDates(EMPTY_BUNDLE, now), followUpLocalDates(EMPTY_BUNDLE, now))).toEqual({ dates: undefined, followups: undefined })
    expect(alarmLists(dueLocalDates(withFile(EXAMPLE.OK, `${P}/judge/calendar.json`, null), now), [])).toEqual({ dates: undefined, followups: undefined })
  })
  it('应有数据的日子不空：两份都交；补提醒的名单可以合法地是空的（应到规则偏移为 0），照样交', () => {
    const d = dueLocalDates(EXAMPLE.OK, now)
    const f = followUpLocalDates(EXAMPLE.OK, now)
    expect(d.length).toBeGreaterThan(0)
    expect(alarmLists(d, f)).toEqual({ dates: d, followups: f })
    expect(alarmLists(['2026-11-28'], [])).toEqual({ dates: ['2026-11-28'], followups: [] })
    expect(alarmLists(['2026-11-28'], undefined)).toEqual({ dates: ['2026-11-28'], followups: undefined })
  })
  it('交给内存实现：没有日历时保存，原来的两份名单都还在', async () => {
    const r = memoryReminders(undefined, true)
    await r.configure({ enabled: true, reminder: '07:40', deadman: '09:00' }, ['2026-11-28'], ['2026-11-30:2026-11-28'])
    const l = alarmLists([], [])
    await r.configure({ enabled: true, reminder: '07:40', deadman: '09:00' }, l.dates, l.followups)
    expect(r.dates()).toEqual(['2026-11-28'])
    expect(r.followups()).toEqual(['2026-11-30:2026-11-28'])
  })
})
