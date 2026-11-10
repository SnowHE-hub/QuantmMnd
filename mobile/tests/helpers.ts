import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import type { Envelope, TodayData } from '../src/contract/types'

export const FIXTURE_DIR = join(__dirname, '..', 'src', 'fixtures')
export const FORBIDDEN: string[] = JSON.parse(
  readFileSync(join(__dirname, '..', 'scripts', 'forbidden_words.json'), 'utf8'),
).words

export function rawFixture(name: string): string {
  return readFileSync(join(FIXTURE_DIR, `today.${name}.json`), 'utf8')
}

export function fixture(name: string): Envelope<TodayData> {
  return JSON.parse(rawFixture(name)) as Envelope<TodayData>
}

export const FIXTURE_NAMES = ['ok', 'empty', 'late', 'stale', 'failed', 'missing', 'unknown'] as const

export const ZONE = 'Australia/Sydney'
export const ONLINE = { online: true, last_sync_at: '2026-11-26T04:12:00+08:00' }
export const OFFLINE = { online: false, last_sync_at: '2026-11-26T02:12:00+08:00' }

export function findForbidden(text: string): string[] {
  return FORBIDDEN.filter((w) => text.includes(w))
}
