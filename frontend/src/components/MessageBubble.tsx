import type { ReactNode } from 'react'

/** 用户提问：右侧深色气泡，末角收小，指向"这问题是我问的" */
export function MessageBubble({ children }: { children: ReactNode }) {
  return (
    <div className="mb-4 flex justify-end">
      <div className="max-w-[78%] rounded-[16px_16px_6px_16px] bg-bubble px-[17px] py-[11px] text-[15px] leading-[1.6] text-bubble-ink shadow-[0_1px_2px_rgba(23,28,31,0.08)] max-[720px]:max-w-[88%]">
        {children}
      </div>
    </div>
  )
}
