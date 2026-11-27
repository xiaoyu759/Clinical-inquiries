interface Props {
  /** 由 progress 事件翻译来的业务文案，如「正在检索相关数据」 */
  stage: string
}

/**
 * 加载态只留一句人话 + 三个点 + 两条骨架。
 * 不展示节点、耗时、步骤数——那是给工程师看的。
 */
export function LoadingState({ stage }: Props) {
  return (
    <div>
      <div
        className="flex items-center gap-2.5 pt-1 pb-0.5 text-[14.5px] text-ink-3"
        role="status"
        aria-live="polite"
      >
        <span className="dots" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        {stage || '正在检索与生成'}
      </div>

      <div className="mt-3.5 grid gap-2" aria-hidden="true">
        <div className="shimmer-line w-[92%]" />
        <div className="shimmer-line w-[68%]" />
      </div>
    </div>
  )
}
