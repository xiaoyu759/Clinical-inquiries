import type { CaliberInfo } from '../lib/caliber'

/**
 * 数据口径面板：替代原来的「查看 SQL」。
 * 业务人员要知道的是「这份数从哪来、怎么算的、什么时候跑的」，不是 SQL 长什么样。
 */
export function DataCaliber({ info }: { info: CaliberInfo }) {
  const rows: { label: string; value: string }[] = [
    { label: '数据来源', value: info.source },
    { label: '统计口径', value: info.definition },
    { label: '更新时间', value: `查询于 ${info.updatedAt}` },
  ]

  return (
    <div>
      <div className="flex items-center justify-between px-0.5 pb-2 text-[12px] text-ink-3">
        <span>口径说明</span>
        {info.isPlaceholder && (
          <span className="rounded-full bg-wash px-2 py-0.5 text-[11px] text-ink-3">
            口径示例
          </span>
        )}
      </div>

      <dl className="space-y-3 rounded-xl bg-surface-2 px-4 py-4 text-[13.5px]">
        {rows.map((row) => (
          <div
            key={row.label}
            className="grid grid-cols-[72px_minmax(0,1fr)] gap-3"
          >
            <dt className="text-ink-3">{row.label}</dt>
            <dd className="text-ink-2">{row.value}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}
