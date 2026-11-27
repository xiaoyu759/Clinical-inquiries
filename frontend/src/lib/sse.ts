import type {
  IncomingEvent,
  NodeName,
  NodeStatus,
  ProgressEvent,
} from '../types'

/** 解析出的一帧原始 SSE 报文 */
export interface RawFrame {
  event: string
  data: string
  id?: string
}

/**
 * 增量 SSE 解析器。
 *
 * 关键点：网络分片不会按帧边界对齐，一个 JSON 可能被拆成两个 chunk，
 * 所以必须保留 buffer，只在遇到空行（\r?\n\r?\n）时才切帧；
 * 心跳帧只有一行 `: ping`，解析后 data 为空，直接丢弃。
 */
export function createFrameParser() {
  let buffer = ''

  const parseFrame = (frame: string): RawFrame | null => {
    const lines = frame.split(/\r?\n/)
    let event = 'message'
    let id: string | undefined
    const data: string[] = []

    for (const line of lines) {
      if (!line || line.startsWith(':')) continue
      const colon = line.indexOf(':')
      const field = colon === -1 ? line : line.slice(0, colon)
      let value = colon === -1 ? '' : line.slice(colon + 1)
      if (value.startsWith(' ')) value = value.slice(1)

      if (field === 'event') event = value
      else if (field === 'data') data.push(value)
      else if (field === 'id') id = value
    }

    if (data.length === 0) return null
    return { event, data: data.join('\n'), id }
  }

  return {
    push(chunk: string): RawFrame[] {
      buffer += chunk
      const frames: RawFrame[] = []
      for (;;) {
        const match = /\r?\n\r?\n/.exec(buffer)
        if (!match) break
        const raw = buffer.slice(0, match.index)
        buffer = buffer.slice(match.index + match[0].length)
        const frame = parseFrame(raw)
        if (frame) frames.push(frame)
      }
      return frames
    },
    flush(): RawFrame[] {
      const rest = buffer.trim()
      buffer = ''
      if (!rest) return []
      const frame = parseFrame(rest)
      return frame ? [frame] : []
    },
  }
}

const NODE_NAMES: readonly string[] = [
  'extract_keywords',
  'recall_fields',
  'recall_metrics',
  'recall_values',
  'build_context',
  'generate_sql',
  'validate_sql',
  'fix_sql',
  'execute_sql',
]

const NODE_STATUSES: readonly string[] = [
  'started',
  'succeeded',
  'failed',
  'retrying',
]

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function asNode(value: unknown): NodeName | null {
  return typeof value === 'string' && NODE_NAMES.includes(value)
    ? (value as NodeName)
    : null
}

function asNodeStatus(value: unknown): NodeStatus | null {
  return typeof value === 'string' && NODE_STATUSES.includes(value)
    ? (value as NodeStatus)
    : null
}

/**
 * 帧 → 强类型事件。
 * 形状不符（后端新增事件、代理塞脏数据）就返回 null 丢弃，不让一条坏帧炸掉整条流。
 */
export function toIncoming(frame: RawFrame): IncomingEvent | null {
  let payload: unknown
  try {
    payload = JSON.parse(frame.data)
  } catch {
    return null
  }
  if (!isRecord(payload)) return null

  if (frame.event === 'progress') {
    const node = asNode(payload.node)
    const status = asNodeStatus(payload.status)
    if (!node || !status) return null
    const data: ProgressEvent = {
      request_id: text(payload.request_id),
      node,
      status,
      message: text(payload.message),
    }
    return { type: 'progress', data }
  }

  if (frame.event === 'result') {
    const result = payload.result
    if (!isRecord(result)) return null
    const rows = Array.isArray(result.rows)
      ? result.rows.filter(isRecord)
      : []
    return {
      type: 'result',
      data: {
        request_id: text(payload.request_id),
        result: {
          columns: Array.isArray(result.columns)
            ? result.columns.map((column) => String(column))
            : [],
          rows: rows as Record<string, unknown>[],
          row_count: Number(result.row_count ?? rows.length),
          truncated: Boolean(result.truncated),
        },
        warnings: Array.isArray(payload.warnings)
          ? payload.warnings.map((item) => String(item))
          : [],
      },
    }
  }

  if (frame.event === 'error') {
    return {
      type: 'error',
      data: {
        request_id: text(payload.request_id),
        code: text(payload.code) || 'internal_error',
        message: text(payload.message),
        node: asNode(payload.node),
      },
    }
  }

  return null
}

/** 传输层抽象：真实 SSE 与本地演示脚本共用同一签名，方便替换与离线验证 */
export type Transport = (
  query: string,
  signal: AbortSignal,
  emit: (event: IncomingEvent) => void,
) => Promise<void>

export class HttpError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'HttpError'
    this.status = status
  }
}

/**
 * fetch + ReadableStream 实现 SSE 客户端。
 *
 * 为什么不用 EventSource：它只支持 GET，而后端是 POST + JSON body。
 */
export const httpTransport: Transport = async (query, signal, emit) => {
  const response = await fetch('/api/v1/query', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify({ query }),
    signal,
  })

  if (!response.ok) {
    const detail = await response.text().catch(() => '')
    throw new HttpError(response.status, detail.slice(0, 300))
  }
  if (!response.body) {
    throw new Error('当前浏览器不支持流式响应')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const parser = createFrameParser()

  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      for (const frame of parser.push(decoder.decode(value, { stream: true }))) {
        const event = toIncoming(frame)
        if (event) emit(event)
      }
    }
    for (const frame of parser.flush()) {
      const event = toIncoming(frame)
      if (event) emit(event)
    }
  } finally {
    reader.releaseLock()
  }
}
