// 把合成导出拼成 tests/data/s1_synth/s1_blocks.json（合成数据，不含任何真实账户或真实行情）。
//
// 复现步骤（Judge 2.0 的 P3-21）：
//   1. 在 WSL 里取导出分支的只读快照，不碰那个工作树：
//        git -C <qmv2-series-be 仓库> archive 112cdb1 | tar -x -C /tmp/qm_s1_112cdb1
//   2. 把同目录的 gen_samples.py、gen_samples_long.py 放到 /tmp/qm_s1_112cdb1 根下，用 qm-gpu 环境的 python 各跑一次：
//        gen_samples.py      用 S1 测试自带的合成世界（tests/v2/test_mobile_export_series.py 的
//                            make_world、write_ledger(LEDGER_DAYS, FACTORS)、write_stocks、add_history）导出一次，
//                            输出到 /tmp/qm_s1_samples/files/
//        gen_samples_long.py 同一合成世界，账本换成 300 个交易日（截止 D；净值是脚本里写死的正弦加线性公式，
//                            一档、二档第 2 天建仓），导出的纸面汇总在 /tmp/qm_s1_samples_long/paper_summary_long.json
//   3. 把这两个目录拷到本机某处 <dir>，运行：
//        node assemble_s1_blocks.mjs <dir> <输出路径>
// 只取图表三块和它们的说明；个股键改成号段合法、但交易所没有发过的占位代码（688000.SH、300000.SZ、000000.SZ），一看就是合成的。
// 不用 999001.SH 这类不存在的号段：客户端的金额样式检查（findViolation，照后端隐私闸）只把真实号段形状的 6 位数当代码，
// 999001 会被当成裸大数字拒收，样例就过不了下面那道核对。
import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

const [dir, outPath] = process.argv.slice(2)
if (!dir || !outPath) throw new Error('用法：node assemble_s1_blocks.mjs <样例目录> <输出路径>')
const rd = (f) => JSON.parse(readFileSync(join(dir, f), 'utf8'))

const p = rd('qm_s1_samples/files/judge__paper_summary.json').data
const pl = rd('qm_s1_samples_long/paper_summary_long.json').data
const sb = rd('qm_s1_samples/files/judge__scoreboard.json').data
// 合成世界里的文件名 → 样例里的合成代码
const RENAME = { '600109_sh': '688000.SH', '600000_sh': '300000.SZ', '000001_sz': '000000.SZ' }
const stocks = {}
for (const [file, code] of Object.entries(RENAME)) {
  const d = rd(`qm_s1_samples/files/research__stock_${file}.json`).data
  stocks[code] = { prices: d.prices, prices_note: d.prices_note }
}

const out = {
  _source:
    '合成数据，不含任何真实账户或真实行情。生成方法见本文件旁边 gen/ 目录里 assemble_s1_blocks.mjs 的文件头：' +
    '在导出分支 v2/export-series 提交 112cdb1 的 git archive 副本上，用 S1 测试自带的合成世界' +
    '（tests/v2/test_mobile_export_series.py 的 make_world、write_ledger、write_stocks、add_history）导出一次（gen/gen_samples.py）；' +
    'paper_long 是同一合成世界换成 300 个交易日的账本（gen/gen_samples_long.py，净值为脚本里的正弦加线性公式）。' +
    '只取图表三块和它们的说明（纸面两份另带同一导出的 tiers、tier_note 汇总）。个股键改成号段合法、但交易所没有发过的占位代码 688000.SH、300000.SZ、000000.SZ' +
    '（合成世界里原来叫 600109.SH、600000.SH、000001.SZ），一看就知道不是真股票；' +
    '没用 999001.SH 这类不存在的号段，是因为客户端的金额样式检查（照后端隐私闸）只认真实号段形状的 6 位数是代码，999001 会被当成裸大数字拒收。首次生成 2026-11-20，改键 2026-11-20（Judge 2.0 的 P3-21）。',
  // tiers、tier_note 是同一份导出的对比表汇总（批次 2.2 纸面图：读数和对比表的核对、示例模式的纸面文件）
  paper_short: { tiers: p.tiers, tier_note: p.tier_note, series: p.series, series_note: p.series_note },
  paper_long: { tiers: pl.tiers, tier_note: pl.tier_note, series: pl.series, series_note: pl.series_note },
  stocks,
  scoreboard_rows: sb.rows.map((r) => ({ object: r.object, progress: r.progress, progress_note: r.progress_note })),
}
writeFileSync(outPath, JSON.stringify(out, null, 1) + '\n')
console.log(Object.keys(out), Object.keys(stocks), out.scoreboard_rows.map((r) => r.object))
