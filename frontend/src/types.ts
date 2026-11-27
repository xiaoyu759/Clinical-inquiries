/**
 * 与后端 SSE 契约一一对应（app/core/sse.py + app/agent/state.py）。
 * 只放「传输层」类型；展示用的派生类型放 lib/insight.ts。
 */

export type NodeName =
  | 'extract_keywords'
  | 'recall_fields'
  | 'recall_metrics'
  | 'recall_values'
  | 'build_context'
  | 'generate_sql'
  | 'validate_sql'
  | 'fix_sql'
  | 'execute_sql'

export type NodeStatus = 'started' | 'succeeded' | 'failed' | 'retrying'

export interface ProgressEvent {
  request_id: string
  node: NodeName
  status: NodeStatus
  message: string
}

export interface QueryResult {
  columns: string[]
  rows: Record<string, unknown>[]
  row_count: number
  truncated: boolean
}

export interface ResultEvent {
  request_id: string
  result: QueryResult
  warnings: string[]
}

export type ErrorCode =
  | 'timeout'
  | 'query_failed'
  | 'no_result'
  | 'internal_error'

export interface ErrorEvent {
  request_id: string
  code: ErrorCode | string
  message: string
  node: NodeName | null
}

/** 解析后的单帧事件，transport 层统一成这个形状交给 hook */
export type IncomingEvent =
  | { type: 'progress'; data: ProgressEvent }
  | { type: 'result'; data: ResultEvent }
  | { type: 'error'; data: ErrorEvent }

export type QueryStatus = 'idle' | 'streaming' | 'done' | 'error'

export interface QueryState {
  status: QueryStatus
  requestId: string | null
  /** 已经过业务化翻译的进度文案，如「正在检索相关数据」 */
  stage: string
  result: QueryResult | null
  warnings: string[]
  error: { code: string; message: string } | null
  /** 收到终态的时间戳，用于口径面板里的「查询时间」 */
  finishedAt: number | null
}
