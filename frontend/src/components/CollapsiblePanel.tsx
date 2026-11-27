import type { ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { cn } from '../lib/cn'

interface TriggerProps {
  icon: LucideIcon
  label: string
  openLabel: string
  open: boolean
  onToggle: () => void
}

/**
 * 折叠入口。与面板主体分开成两个组件，是为了让三个按钮排在同一行、
 * 而面板展开后又能独占整行宽度（放在一个 flex 容器里会互相挤）。
 */
export function PanelTrigger({
  icon: Icon,
  label,
  openLabel,
  open,
  onToggle,
}: TriggerProps) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={open}
      className={cn(
        'inline-flex h-8 items-center gap-[7px] rounded-full border border-line bg-card px-[13px] text-[13px] text-ink-2 transition',
        'hover:border-transparent hover:bg-wash hover:text-accent',
        'aria-expanded:border-transparent aria-expanded:bg-wash aria-expanded:text-accent',
      )}
    >
      <Icon
        className={cn('size-3 transition-transform', open && 'rotate-45')}
        aria-hidden="true"
      />
      {open ? openLabel : label}
    </button>
  )
}

export function CollapsiblePanel({
  open,
  children,
}: {
  open: boolean
  children: ReactNode
}) {
  if (!open) return null
  return <div className="panel-in mt-3.5">{children}</div>
}
