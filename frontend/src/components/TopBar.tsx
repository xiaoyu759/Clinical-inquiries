import { useState } from 'react'
import { History, Moon, Sun } from 'lucide-react'
import type { HistoryEntry } from '../lib/history'
import { HistoryPopover } from './HistoryPopover'

interface Props {
  statusText: string
  statusHint: string
  theme: 'light' | 'dark'
  onToggleTheme: () => void
  history: HistoryEntry[]
  onPickHistory: (question: string) => void
  onAskHistory: (question: string) => void
  onClearHistory: () => void
}

export function TopBar({
  statusText,
  statusHint,
  theme,
  onToggleTheme,
  history,
  onPickHistory,
  onAskHistory,
  onClearHistory,
}: Props) {
  const [historyOpen, setHistoryOpen] = useState(false)

  return (
    <header className="relative z-20 flex-none border-b border-line-soft bg-paper/90 backdrop-blur-md">
      <div className="relative mx-auto flex h-[62px] max-w-[760px] items-center gap-3.5 px-7 max-[720px]:h-14 max-[720px]:px-4">
        <div className="flex items-center gap-[9px]">
          <span className="grid size-[26px] flex-none place-items-center rounded-[8px] bg-accent text-white dark:text-[#0a1013]">
            <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path
                d="M1.6 8.4h2.6l1.5-4.2 2 8 1.7-5.4 1.2 2.2h2.8"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </span>
          <h1 className="text-[16.5px] leading-none font-semibold tracking-[0.04em]">
            临床问数
          </h1>

          <span
            className="ml-1.5 inline-flex items-center gap-1.5 rounded-full bg-wash px-2.5 py-1 text-xs text-ink-2 max-[560px]:ml-0.5 max-[560px]:bg-transparent max-[560px]:p-0"
            title={statusHint}
          >
            <span className="size-1.5 rounded-full bg-ok ring-[3px] ring-ok/15" />
            <span className="max-[560px]:hidden">{statusText}</span>
          </span>
        </div>

        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            onClick={() => setHistoryOpen((open) => !open)}
            aria-expanded={historyOpen}
            aria-haspopup="dialog"
            className="inline-flex h-8 items-center gap-1.5 rounded-[9px] px-2.5 text-[13px] text-ink-2 transition hover:bg-line-soft hover:text-ink"
          >
            <History className="size-3.5" aria-hidden="true" />
            <span className="max-[720px]:hidden">历史记录</span>
          </button>

          <button
            type="button"
            onClick={onToggleTheme}
            aria-label={theme === 'dark' ? '切换浅色模式' : '切换深色模式'}
            title={theme === 'dark' ? '切换浅色模式' : '切换深色模式'}
            className="grid size-8 place-items-center rounded-[9px] text-ink-2 transition hover:bg-line-soft hover:text-ink"
          >
            {theme === 'dark' ? (
              <Moon className="size-4" aria-hidden="true" />
            ) : (
              <Sun className="size-4" aria-hidden="true" />
            )}
          </button>
        </div>

        <HistoryPopover
          items={history}
          open={historyOpen}
          onClose={() => setHistoryOpen(false)}
          onPick={(question) => {
            onPickHistory(question)
            setHistoryOpen(false)
          }}
          onAsk={(question) => {
            onAskHistory(question)
            setHistoryOpen(false)
          }}
          onClear={onClearHistory}
        />
      </div>
    </header>
  )
}
