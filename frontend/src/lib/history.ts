import { makeId } from './conversation'

/**
 * 会话历史（本地轻量存储）
 *
 * 只存「问了什么、什么时候问的」，不存结果——结果体积大且随时可能变，
 * 用户点历史时重新跑一次才是可信的。localStorage 在隐私模式/配额满时会抛，
 * 这里全部吞掉：历史是便利功能，不能因为它挡住问数主流程。
 */

export const STORAGE_KEY = 'medq.history.v1'

/** 最多保留多少条，超出丢最旧的 */
const MAX_ITEMS = 20

export interface HistoryEntry {
  id: string
  question: string
  timestamp: number
}

function isEntry(value: unknown): value is HistoryEntry {
  if (typeof value !== 'object' || value === null) return false
  const item = value as Record<string, unknown>
  return (
    typeof item.id === 'string' &&
    typeof item.question === 'string' &&
    typeof item.timestamp === 'number' &&
    item.question.trim() !== ''
  )
}

export function loadHistory(): HistoryEntry[] {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter(isEntry)
      .sort((left, right) => right.timestamp - left.timestamp)
      .slice(0, MAX_ITEMS)
  } catch {
    return []
  }
}

function save(items: HistoryEntry[]) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(items))
  } catch {
    // 隐私模式禁写、配额满：静默放弃
  }
}

/** 记录一次提问：同问题去重并提到最前，返回新列表 */
export function pushHistory(question: string): HistoryEntry[] {
  const text = question.trim()
  if (!text) return loadHistory()

  const rest = loadHistory().filter((item) => item.question !== text)
  const next = [
    { id: makeId(), question: text, timestamp: Date.now() },
    ...rest,
  ].slice(0, MAX_ITEMS)

  save(next)
  return next
}

export function clearHistory(): HistoryEntry[] {
  save([])
  return []
}

const DAY_MS = 86_400_000

/** 今天 → 16:04；昨天 → 昨天；今年更早 → 11月20日；跨年 → 2025/12/31 */
export function formatWhen(timestamp: number, now = Date.now()): string {
  const date = new Date(timestamp)
  const current = new Date(now)
  const startOfToday = new Date(
    current.getFullYear(),
    current.getMonth(),
    current.getDate(),
  ).getTime()

  if (timestamp >= startOfToday) {
    const hour = String(date.getHours()).padStart(2, '0')
    const minute = String(date.getMinutes()).padStart(2, '0')
    return `${hour}:${minute}`
  }

  if (timestamp >= startOfToday - DAY_MS) return '昨天'

  if (date.getFullYear() === current.getFullYear()) {
    return `${date.getMonth() + 1}月${date.getDate()}日`
  }

  return `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()}`
}
