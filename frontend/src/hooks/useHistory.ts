import { useCallback, useEffect, useState } from 'react'
import {
  clearHistory,
  loadHistory,
  pushHistory,
  STORAGE_KEY,
  type HistoryEntry,
} from '../lib/history'

/** localStorage 里的会话历史，带跨标签页同步 */
export function useHistory() {
  const [items, setItems] = useState<HistoryEntry[]>(loadHistory)

  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      // key 为 null 表示 clear()，也要刷新
      if (event.key === null || event.key === STORAGE_KEY) setItems(loadHistory())
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])

  const record = useCallback((question: string) => {
    setItems(pushHistory(question))
  }, [])

  const clear = useCallback(() => {
    setItems(clearHistory())
  }, [])

  return { items, record, clear }
}
