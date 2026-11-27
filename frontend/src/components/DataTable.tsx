import type { QueryResult } from '../types'
import { formatCell } from '../lib/insight'
import { cn } from '../lib/cn'

function isNumericColumn(
  rows: Record<string, unknown>[],
  column: string,
): boolean {
  const sample = rows.slice(0, 20)
  if (sample.length === 0) return false
  return sample.every((row) => {
    const value = row[column]
    if (typeof value === 'number') return Number.isFinite(value)
    if (typeof value === 'string' && value.trim() !== '') {
      return !Number.isNaN(Number(value))
    }
    return false
  })
}

export function DataTable({ result }: { result: QueryResult }) {
  const columns = result.columns.length > 0 ? result.columns : Object.keys(result.rows[0] ?? {})
  const numeric = new Set(columns.filter((column) => isNumericColumn(result.rows, column)))
  const total = result.row_count || result.rows.length

  return (
    <div>
      <div className="flex items-center justify-between px-0.5 pb-2 text-[12px] text-ink-3">
        <span>共 {total} 行</span>
        {result.truncated && <span className="text-warn">仅展示前 1000 行</span>}
      </div>

      <div className="max-h-[340px] overflow-auto rounded-xl ring-1 ring-line-soft">
        <table className="w-full border-collapse text-[13.5px]">
          <thead className="sticky top-0 z-10 bg-card">
            <tr>
              {columns.map((column) => (
                <th
                  key={column}
                  scope="col"
                  className={cn(
                    'border-b border-line px-2.5 py-2 text-[12px] font-medium tracking-[0.04em] whitespace-nowrap text-ink-3',
                    numeric.has(column) ? 'text-right' : 'text-left',
                  )}
                >
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {result.rows.map((row, index) => (
              <tr
                key={index}
                className="transition-colors hover:bg-wash/60 [&:last-child>td]:border-b-0"
              >
                {columns.map((column) => (
                  <td
                    key={column}
                    className={cn(
                      'border-b border-line-soft px-2.5 py-2.5 text-ink-2',
                      numeric.has(column) && 'text-right tabular-nums text-ink',
                    )}
                  >
                    {formatCell(row[column])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
