import { useMemo, useState } from 'react'
import { BookOpen, Download, Plus } from 'lucide-react'
import type { Answer } from '../lib/conversation'
import { buildCaliber } from '../lib/caliber'
import { toPlainWarnings } from '../lib/copy'
import { downloadResultCsv } from '../lib/csv'
import { buildInsight, detectSeries } from '../lib/insight'
import { CollapsiblePanel, PanelTrigger } from './CollapsiblePanel'
import { DataCaliber } from './DataCaliber'
import { DataChart } from './DataChart'
import { DataTable } from './DataTable'
import { EmptyState } from './EmptyState'
import { WarningsBanner } from './WarningsBanner'

interface Props {
  answer: Answer
  onRelax: () => void
}

export function AnswerCard({ answer, onRelax }: Props) {
  const [rowsOpen, setRowsOpen] = useState(false)
  const [caliberOpen, setCaliberOpen] = useState(false)

  const series = useMemo(() => detectSeries(answer.result), [answer.result])
  const insight = useMemo(
    () => answer.insight ?? buildInsight(answer.result, series),
    [answer.insight, answer.result, series],
  )
  const warnings = useMemo(
    () =>
      toPlainWarnings(answer.warnings, {
        truncated: answer.result.truncated,
      }),
    [answer.warnings, answer.result.truncated],
  )
  const caliber = useMemo(
    () => buildCaliber(answer.queriedAt),
    [answer.queriedAt],
  )

  const empty = answer.result.rows.length === 0
  const exportName = series?.valueColumn ?? '查询结果'

  return (
    <article className="mb-4 rounded-card bg-card p-6 pb-5 shadow-card dark:ring-1 dark:ring-line max-[720px]:p-4 max-[720px]:pb-4">
      <h2 className="text-[17px] leading-[1.62] font-normal tracking-[0.01em]">
        {insight.lede}
      </h2>

      {insight.kpis.length > 0 && (
        <dl className="mt-4.5 mb-1 flex flex-wrap gap-y-1">
          {insight.kpis.map((kpi) => (
            <div
              key={kpi.label}
              className="min-w-24 flex-1 border-l border-line px-4 first:border-l-0 first:pl-0"
            >
              <dt className="mb-0.5 text-[12px] tracking-[0.02em] text-ink-3">
                {kpi.label}
              </dt>
              <dd className="text-[21px] leading-[1.25] font-semibold tracking-[-0.01em] tabular-nums">
                {kpi.value}
                {kpi.unit && (
                  <span className="ml-1 text-[12.5px] font-medium text-ink-3">
                    {kpi.unit}
                  </span>
                )}
              </dd>
              {kpi.hint && (
                <div className="mt-0.5 truncate text-[11px] text-ink-4">
                  {kpi.hint}
                </div>
              )}
            </div>
          ))}
        </dl>
      )}

      {series && !empty && <DataChart series={series} />}

      <WarningsBanner items={warnings} />

      {empty && <EmptyState onRelax={onRelax} />}

      <div className="mt-5 flex flex-wrap items-center gap-2">
        {!empty && (
          <button
            type="button"
            onClick={() => downloadResultCsv(answer.result, exportName)}
            className="inline-flex h-8 items-center gap-[7px] rounded-full bg-wash px-3.5 text-[13px] text-accent transition hover:bg-accent hover:text-white dark:hover:text-[#0a1013]"
          >
            <Download className="size-3.5" aria-hidden="true" />
            导出为 Excel
          </button>
        )}

        {!empty && (
          <PanelTrigger
            icon={Plus}
            label="查看明细数据"
            openLabel="收起明细"
            open={rowsOpen}
            onToggle={() => setRowsOpen((open) => !open)}
          />
        )}

        <PanelTrigger
          icon={BookOpen}
          label="查看数据口径"
          openLabel="收起口径"
          open={caliberOpen}
          onToggle={() => setCaliberOpen((open) => !open)}
        />

        {answer.isDemo && (
          <span className="ml-auto text-[11px] text-ink-4">示例数据</span>
        )}
      </div>

      <CollapsiblePanel open={rowsOpen}>
        <DataTable result={answer.result} />
      </CollapsiblePanel>

      <CollapsiblePanel open={caliberOpen}>
        <DataCaliber info={caliber} />
      </CollapsiblePanel>
    </article>
  )
}
