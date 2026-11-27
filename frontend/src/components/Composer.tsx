import { useEffect, useRef, type FormEvent } from 'react'
import { ArrowUp, Square } from 'lucide-react'

interface Props {
  value: string
  onChange: (value: string) => void
  onSubmit: () => void
  onCancel: () => void
  streaming: boolean
  suggestions: string[]
}

export function Composer({
  value,
  onChange,
  onSubmit,
  onCancel,
  streaming,
  suggestions,
}: Props) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  // 自适应高度：空的时候是单行，长问题时最多长到 176px 再内部滚动
  useEffect(() => {
    const element = textareaRef.current
    if (!element) return
    element.style.height = 'auto'
    element.style.height = `${Math.min(element.scrollHeight, 176)}px`
  }, [value])

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!streaming) onSubmit()
  }

  return (
    <div className="composer-fade relative flex-none bg-paper px-0 pt-7.5 pb-4 max-[720px]:pt-5.5 max-[720px]:pb-3">
      <div className="mx-auto max-w-[760px] px-7 max-[720px]:px-4">
        <div className="flex flex-wrap items-center gap-[7px] px-0.5 pt-1.5 pb-2.5">
          {suggestions.map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => onChange(item)}
              className="h-7 rounded-full border border-line px-2.5 text-[12.5px] whitespace-nowrap text-ink-3 transition hover:border-accent/35 hover:bg-wash hover:text-accent max-[560px]:last:hidden"
            >
              {item}
            </button>
          ))}
        </div>

        <form
          onSubmit={submit}
          className="rounded-box border border-line bg-card px-4 pt-1.5 pb-2 shadow-box transition focus-within:border-accent/45 focus-within:ring-[3px] focus-within:ring-accent/10"
        >
          <label htmlFor="ask" className="sr-only">
            提问
          </label>
          <textarea
            id="ask"
            ref={textareaRef}
            rows={1}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault()
                if (!streaming) onSubmit()
              }
            }}
            placeholder="想问什么？例如：上个月各科室门诊量"
            className="block max-h-44 w-full resize-none bg-transparent py-2.5 text-[15px] leading-[1.6] text-ink outline-none placeholder:text-ink-4"
          />

          <div className="flex items-center justify-between gap-3 pl-0.5">
            <span className="text-[11.5px] text-ink-4 max-[720px]:hidden">
              Enter 发送 · Shift + Enter 换行
            </span>

            {streaming ? (
              <button
                type="button"
                onClick={onCancel}
                aria-label="停止生成"
                className="grid size-[34px] flex-none place-items-center rounded-full bg-bubble text-bubble-ink transition hover:opacity-90 dark:bg-accent dark:text-[#0a1013]"
              >
                <Square className="size-3 fill-current" aria-hidden="true" />
              </button>
            ) : (
              <button
                type="submit"
                aria-label="发送"
                className="grid size-[34px] flex-none place-items-center rounded-full bg-bubble text-bubble-ink transition hover:-translate-y-px disabled:opacity-40 dark:bg-accent dark:text-[#0a1013]"
                disabled={value.trim() === ''}
              >
                <ArrowUp className="size-4" aria-hidden="true" />
              </button>
            )}
          </div>
        </form>

        <p className="mt-2 text-center text-[11.5px] text-ink-4">
          回答由 AI 生成，涉及经营决策的关键数据请复核。
        </p>
      </div>
    </div>
  )
}
