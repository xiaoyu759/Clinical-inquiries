import type { QueryResult } from '../types'
import { formatCell } from './insight'

function escapeCell(value: string): string {
  return /[",\r\n]/.test(value) ? `"${value.replace(/"/g, '""')}"` : value
}

export function toCsv(
  columns: string[],
  rows: Record<string, unknown>[],
): string {
  const header = columns.map((column) => escapeCell(column)).join(',')
  const body = rows.map((row) =>
    columns.map((column) => escapeCell(formatCell(row[column]))).join(','),
  )
  return [header, ...body].join('\r\n')
}

function stamp(date = new Date()): string {
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}-${pad(
    date.getHours(),
  )}${pad(date.getMinutes())}`
}

/**
 * 先按 CSV 导出（Excel 可直接打开）。
 * 文件名带时间戳，避免连续导出互相覆盖；开头加 BOM，中文列名在 Excel 里才不会乱码。
 */
export function downloadResultCsv(
  result: QueryResult,
  baseName = '查询结果',
): void {
  const csv = toCsv(result.columns, result.rows)
  const blob = new Blob([`\ufeff${csv}`], {
    type: 'text/csv;charset=utf-8',
  })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${baseName}-${stamp()}.csv`
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}
