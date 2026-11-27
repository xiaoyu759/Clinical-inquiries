import type { CSSProperties } from 'react'
import { formatNumber, type NumericSeries } from '../lib/insight'

const MAX_BARS = 12

/**
 * 条形图：纯 div + CSS 生长动画，不引图表库。
 * 业务人员只看「谁高谁低」，不需要坐标轴、网格线和 tooltip——那些反而增加噪音。
 */
export function DataChart({ series }: { series: NumericSeries }) {
  const visible = series.points.slice(0, MAX_BARS)
  const max = Math.max(...visible.map((point) => point.value), 1)
  const hidden = series.points.length - visible.length
  // 只有「唯一最大值」才配得上强调色；并列第一时全部同色，避免暗示某个科室更高
  const peakCount = visible.filter((point) => point.value === max).length
  const highlightPeak = peakCount === 1

  return (
    <figure className="mt-5">
      <figcaption className="mb-3.5 flex items-baseline justify-between gap-3">
        <span className="text-[13.5px] font-semibold text-ink-2">
          {series.valueColumn}
        </span>
        <span className="text-[11.5px] text-ink-4">
          按「{series.labelColumn}」· 共 {series.points.length} 项
        </span>
      </figcaption>

      <div className="grid gap-[9px]">
        {visible.map((point, index) => (
          <div
            key={`${point.label}-${index}`}
            className="grid grid-cols-[88px_minmax(0,1fr)_54px] items-center gap-3 max-[720px]:grid-cols-[74px_minmax(0,1fr)_46px] max-[720px]:gap-[9px]"
          >
            <span
              className="truncate text-[13px] text-ink-2 max-[720px]:text-[12.5px]"
              title={point.label}
            >
              {point.label}
            </span>

            <span className="relative h-[9px] overflow-hidden rounded-[5px] bg-line-soft">
              <span
                className={
                  highlightPeak && point.value === max
                    ? 'bar-fill absolute inset-y-0 left-0 rounded-[5px] bg-accent'
                    : 'bar-fill absolute inset-y-0 left-0 rounded-[5px] bg-accent-2 opacity-85'
                }
                style={
                  {
                    '--w': `${Math.max((point.value / max) * 100, 1.5)}%`,
                    '--d': `${120 + index * 45}ms`,
                  } as CSSProperties
                }
              />
            </span>

            <span className="text-right text-[12.5px] tabular-nums text-ink-2">
              {formatNumber(point.value)}
            </span>
          </div>
        ))}
      </div>

      {hidden > 0 && (
        <p className="mt-2.5 text-[11.5px] text-ink-4">
          另有 {hidden} 项未展示，可在明细数据中查看。
        </p>
      )}
    </figure>
  )
}
