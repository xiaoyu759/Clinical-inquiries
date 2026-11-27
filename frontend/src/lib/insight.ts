import type { QueryResult } from '../types'

export interface SeriesPoint {
  label: string
  value: number
}

export interface NumericSeries {
  labelColumn: string
  valueColumn: string
  points: SeriesPoint[]
  max: number
  min: number
}

export interface Kpi {
  label: string
  value: string
  unit?: string
  hint?: string
  tone?: 'up'
}

export interface Insight {
  lede: string
  kpis: Kpi[]
}

const MAX_LABEL_CHARS = 14
const MAX_POINTS = 200

export function formatNumber(value: number): string {
  const rounded = Math.round(value * 100) / 100
  return rounded.toLocaleString('zh-CN', {
    maximumFractionDigits: Number.isInteger(rounded) ? 0 : 2,
  })
}

export function formatCell(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'number') return formatNumber(value)
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (value instanceof Date) return value.toISOString().slice(0, 10)
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value)
    } catch {
      return '—'
    }
  }
  return String(value)
}

function toNumber(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function clip(label: string): string {
  return label.length > MAX_LABEL_CHARS
    ? `${label.slice(0, MAX_LABEL_CHARS)}…`
    : label
}

function numericRatio(rows: Record<string, unknown>[], column: string): number {
  let filled = 0
  let numeric = 0
  for (const row of rows) {
    const raw = row[column]
    if (raw === null || raw === undefined || raw === '') continue
    filled += 1
    if (toNumber(raw) !== null) numeric += 1
  }
  return filled === 0 ? 0 : numeric / filled
}

/**
 * 从任意结果集里猜出「能画条形图」的两列。
 *
 * 判定很保守：数值列要求 80% 以上非空值可转成数字，标签列取第一个非数值列。
 * 猜不出来就不画图——宁可不画，也不要画一张误导人的图。
 */
export function detectSeries(result: QueryResult): NumericSeries | null {
  const { rows, columns } = result
  if (rows.length === 0 || columns.length < 2) return null

  const valueColumn = columns.find((column) => numericRatio(rows, column) >= 0.8)
  if (!valueColumn) return null

  const labelColumn =
    columns.find(
      (column) =>
        column !== valueColumn && numericRatio(rows, column) < 0.5,
    ) ?? valueColumn

  const points: SeriesPoint[] = []
  for (const row of rows.slice(0, MAX_POINTS)) {
    const value = toNumber(row[valueColumn])
    if (value === null) continue
    points.push({ label: clip(formatCell(row[labelColumn])), value })
  }
  if (points.length === 0) return null

  const values = points.map((point) => point.value)
  return {
    labelColumn,
    valueColumn,
    points,
    max: Math.max(...values),
    min: Math.min(...values),
  }
}

/**
 * 没有「一句话总结」字段时，用结果本身拼一句可核对的话。
 * 刻意只取「最高项 / 项数」，不做求和——聚合口径不同，求和会算出错的数。
 */
export function buildInsight(
  result: QueryResult,
  series: NumericSeries | null,
): Insight {
  const count = result.row_count || result.rows.length

  if (count === 0) {
    return { lede: '没有查询到相关数据。', kpis: [] }
  }

  if (series && series.points.length >= 2) {
    const top = series.points.reduce((best, point) =>
      point.value > best.value ? point : best,
    )
    const bottom = series.points.reduce((best, point) =>
      point.value < best.value ? point : best,
    )

    return {
      lede: `按「${series.labelColumn}」汇总，共 ${count} 项；最高是${top.label}，${formatNumber(
        top.value,
      )}。`,
      kpis: [
        { label: '结果项数', value: formatNumber(count), unit: '项' },
        {
          label: '最高',
          value: formatNumber(top.value),
          hint: top.label,
        },
        {
          label: '最低',
          value: formatNumber(bottom.value),
          hint: bottom.label,
        },
      ],
    }
  }

  if (series && series.points.length === 1) {
    const only = series.points[0]
    return {
      lede: `${only.label}：${formatNumber(only.value)}。`,
      kpis: [{ label: '结果项数', value: '1', unit: '项' }],
    }
  }

  return {
    lede: `共查询到 ${count} 条记录。`,
    kpis: [{ label: '结果项数', value: formatNumber(count), unit: '条' }],
  }
}
