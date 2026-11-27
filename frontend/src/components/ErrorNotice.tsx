import { CircleAlert, RotateCw } from 'lucide-react'
import { errorCopy } from '../lib/copy'

interface Props {
  code: string
  message: string
  onRetry?: () => void
}

/**
 * 错误气泡：标题是人话 + 下一步动作；原始 message 收成一行补充说明。
 * code 不直接展示给业务人员，保留在 data 属性里便于排查。
 */
export function ErrorNotice({ code, message, onRetry }: Props) {
  const { title, hint } = errorCopy(code)

  return (
    <div
      data-code={code}
      className="rounded-card border border-danger/25 bg-danger-bg px-5 py-4"
    >
      <div className="flex items-center gap-2 text-[14.5px] font-medium text-danger">
        <CircleAlert className="size-4" aria-hidden="true" />
        {title}
      </div>
      <p className="mt-1 text-[13px] text-ink-2">{hint}</p>
      {message && (
        <p className="mt-1.5 line-clamp-2 text-[12px] text-ink-4">{message}</p>
      )}
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="mt-3 inline-flex h-8 items-center gap-1.5 rounded-full border border-line bg-card px-3 text-[13px] text-ink-2 transition hover:border-transparent hover:bg-wash hover:text-accent"
        >
          <RotateCw className="size-3.5" aria-hidden="true" />
          重新提问
        </button>
      )}
    </div>
  )
}
