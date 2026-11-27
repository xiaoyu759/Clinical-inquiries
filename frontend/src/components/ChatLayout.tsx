import { useEffect, useRef, type ReactNode } from 'react'

interface Props {
  header: ReactNode
  composer: ReactNode
  children: ReactNode
  /** 变化即滚到底（新消息、进度推进）；用户手动上滑后不再抢滚动 */
  watch: unknown
}

export function ChatLayout({ header, composer, children, watch }: Props) {
  const scrollerRef = useRef<HTMLElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const pinnedRef = useRef(true)
  const previousWatchRef = useRef(watch)

  useEffect(() => {
    const element = scrollerRef.current
    if (!element) return

    // 首次渲染停在顶部：打开会话先看到「问了什么」。
    // 用「watch 是否变化」判断，而不是 mount 标记——StrictMode 下 effect 会重跑，
    // 标记会被第二次执行绕过，而 watch 值不会变。
    if (Object.is(previousWatchRef.current, watch)) return
    previousWatchRef.current = watch

    if (!pinnedRef.current) return
    element.scrollTop = element.scrollHeight
  }, [watch])

  /**
   * 内容变高就追底。
   * 只靠 watch 不够：结果卡从「加载中」长成「图表 + 表格」时高度是异步撑开的，
   * 等 effect 跑完再量就已经晚了，会停在半截卡片上。
   */
  useEffect(() => {
    const content = contentRef.current
    const scroller = scrollerRef.current
    if (!content || !scroller) return

    let firstCallback = true
    const observer = new ResizeObserver(() => {
      if (firstCallback) {
        firstCallback = false
        return
      }
      if (!pinnedRef.current) return
      scroller.scrollTop = scroller.scrollHeight
    })
    observer.observe(content)
    return () => observer.disconnect()
  }, [])

  return (
    <div className="flex h-dvh flex-col">
      {header}

      <main
        ref={scrollerRef}
        onScroll={(event) => {
          const el = event.currentTarget
          pinnedRef.current =
            el.scrollHeight - el.scrollTop - el.clientHeight < 120
        }}
        className="thread-scroll flex-1 overflow-x-hidden overflow-y-auto"
      >
        <div
          ref={contentRef}
          className="mx-auto flex min-h-full max-w-[760px] flex-col px-7 pt-6 pb-2 max-[720px]:px-4"
        >
          {children}
        </div>
      </main>

      {composer}
    </div>
  )
}
