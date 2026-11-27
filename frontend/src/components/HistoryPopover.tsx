import { useEffect, useRef } from 'react'
import { CornerUpRight, Trash2 } from 'lucide-react'
import { cn } from '../lib/cn'
import { formatWhen, type HistoryEntry } from '../lib/history'

interface Props {
  items: HistoryEntry[]
  open: boolean
  onClose: () => void
  /** 填回输入框（不改动当前会话，用户可编辑后再发） */
  onPick: (question: string) => void
  /** 直接重新发起这次提问 */
  onAsk: (question: string) => void
  onClear: () => void
}

export function HistoryPopover({
  items,
  open,
  onClose,
  onPick,
  onAsk,
  onClear,
}: Props) {
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return

    const onPointerDown = (event: MouseEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) onClose()
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }

    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open, onClose])

  if (!open) return null

  return (
    <div
      ref={ref}
      role="dialog"
      aria-label="历史记录"
      className={cn(
        'panel-in absolute top-[calc(100%+6px)] right-7 z-30 w-[300px] rounded-[14px]',
        'border border-line bg-card p-2 shadow-pop',
        'max-[720px]:right-4 max-[720px]:left-4 max-[720px]:w-auto',
      )}
    >
      <div className="flex items-baseline justify-between px-2.5 pt-1.5 pb-2 text-[11.5px] tracking-[0.04em] text-ink-4">
        <span>最近提问</span>
        <span>{items.length > 0 ? `共 ${items.length} 条` : '本地保存'}</span>
      </div>

      {items.length === 0 ? (
        <p className="px-2.5 pt-0.5 pb-3 text-[12.5px] leading-[1.7] text-ink-4">
          还没有提问记录。问成功的问题会自动记在这里，方便再问一次。
        </p>
      ) : (
        <ul className="max-h-[336px] overflow-y-auto overscroll-contain">
          {items.map((item) => (
            <li
              key={item.id}
              className="group flex items-center rounded-[9px] transition-colors hover:bg-wash"
            >
              <button
                type="button"
                onClick={() => onPick(item.question)}
                title="填入输入框"
                className="flex min-w-0 flex-1 items-baseline gap-2.5 py-2 pr-1 pl-2.5 text-left text-[13px] text-ink-2 transition group-hover:text-ink"
              >
                <span className="min-w-0 flex-1 truncate">{item.question}</span>
                <span className="flex-none text-[11.5px] text-ink-4">
                  {formatWhen(item.timestamp)}
                </span>
              </button>

              <button
                type="button"
                onClick={() => onAsk(item.question)}
                title="重新提问"
                aria-label={`重新提问：${item.question}`}
                className={cn(
                  'mr-1.5 grid size-6 flex-none place-items-center rounded-[7px] text-ink-4',
                  'opacity-0 transition hover:bg-line-soft hover:text-accent',
                  'group-hover:opacity-100 focus-visible:opacity-100 max-[720px]:opacity-100',
                )}
              >
                <CornerUpRight className="size-3.5" aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}

      {items.length > 0 && (
        <div className="mt-1 border-t border-line-soft pt-1">
          <button
            type="button"
            onClick={onClear}
            className="flex w-full items-center gap-1.5 rounded-[8px] px-2.5 py-1.5 text-[12px] text-ink-4 transition hover:bg-wash hover:text-ink-2"
          >
            <Trash2 className="size-3.5" aria-hidden="true" />
            清空记录
          </button>
        </div>
      )}
    </div>
  )
}
