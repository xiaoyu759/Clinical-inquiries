import { AlertTriangle } from 'lucide-react'

/**
 * 黄条只放业务判断，不放字段名与事件名。
 * 文案转换在 lib/copy.ts 的 toPlainWarnings 里做，组件只管排版。
 */
export function WarningsBanner({ items }: { items: string[] }) {
  if (items.length === 0) return null

  return (
    <div
      role="status"
      className="mt-4 flex gap-2.5 rounded-xl bg-warn-bg px-3.5 py-3 text-[13.5px] leading-[1.6] text-warn-ink"
    >
      <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
      <ul className="space-y-1">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </div>
  )
}
