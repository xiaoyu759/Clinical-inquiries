interface Props {
  onRelax?: () => void
}

/** 空结果：一句解释 + 一个可直接点的下一步，不出现 row_count 这类字段名 */
export function EmptyState({ onRelax }: Props) {
  return (
    <div className="mt-3 rounded-xl bg-surface-2 px-4.5 py-6 text-center">
      <p className="text-[14px] text-ink-2">
        没有查询到相关数据，请尝试放宽查询条件。
      </p>
      {onRelax && (
        <button
          type="button"
          onClick={onRelax}
          className="mt-1.5 rounded-lg px-2.5 py-1 text-[13px] text-accent transition hover:bg-wash"
        >
          放宽到近 3 个月
        </button>
      )}
    </div>
  )
}
