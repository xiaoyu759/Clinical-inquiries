import type { QueryResult } from '../types'
import type { Insight } from './insight'

export interface Answer {
  result: QueryResult
  warnings: string[]
  /** 后端暂时没有「一句话总结」，命中演示脚本时用人工写好的版本 */
  insight?: Insight
  queriedAt: number
  isDemo?: boolean
}

export interface AssistantTurn {
  id: string
  role: 'assistant'
  query: string
  status: 'streaming' | 'done' | 'error'
  stage: string
  answer?: Answer
  error?: { code: string; message: string }
}

export interface UserTurn {
  id: string
  role: 'user'
  text: string
}

export type Turn = UserTurn | AssistantTurn

export function makeId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}
