import { useCallback, useEffect, useReducer, useRef } from 'react'
import { stageText } from '../lib/copy'
import { httpTransport, HttpError, type Transport } from '../lib/sse'
import type { QueryResult, QueryState } from '../types'

const initialState: QueryState = {
  status: 'idle',
  requestId: null,
  stage: '',
  result: null,
  warnings: [],
  error: null,
  finishedAt: null,
}

type Action =
  | { type: 'start' }
  | { type: 'progress'; stage: string }
  | {
      type: 'result'
      requestId: string
      result: QueryResult
      warnings: string[]
      finishedAt: number
    }
  | { type: 'error'; code: string; message: string; finishedAt: number }
  | { type: 'reset' }

function reducer(state: QueryState, action: Action): QueryState {
  switch (action.type) {
    case 'start':
      return {
        ...initialState,
        status: 'streaming',
        stage: '正在理解你的问题',
      }
    case 'progress':
      return state.status === 'streaming'
        ? { ...state, stage: action.stage }
        : state
    case 'result':
      return {
        ...state,
        status: 'done',
        stage: '已完成',
        requestId: action.requestId || state.requestId,
        result: action.result,
        warnings: action.warnings,
        error: null,
        finishedAt: action.finishedAt,
      }
    case 'error':
      return {
        ...state,
        status: 'error',
        stage: '',
        error: { code: action.code, message: action.message },
        finishedAt: action.finishedAt,
      }
    case 'reset':
      return initialState
    default:
      return state
  }
}

interface Options {
  /** 注入自定义传输层：?demo=1 时换成回放脚本，默认走真实 HTTP */
  transport?: Transport
}

/**
 * 一次问数的 SSE 状态机。
 *
 * 为什么不用 EventSource：接口是 POST + JSON body，EventSource 只能发 GET。
 * 这里用 fetch + ReadableStream 手工读流，终止权（取消、卸载、超时兜底）都在自己手里。
 */
export function useQuerySSE(options: Options = {}) {
  const [state, dispatch] = useReducer(reducer, initialState)
  const abortRef = useRef<AbortController | null>(null)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      abortRef.current?.abort()
    }
  }, [])

  const ask = useCallback(
    async (query: string) => {
      abortRef.current?.abort()
      const controller = new AbortController()
      abortRef.current = controller

      dispatch({ type: 'start' })

      let terminal = false
      const transport = options.transport ?? httpTransport

      try {
        await transport(query, controller.signal, (event) => {
          if (!mountedRef.current) return

          if (event.type === 'progress') {
            dispatch({
              type: 'progress',
              stage: stageText(event.data.node, event.data.status),
            })
            return
          }

          terminal = true
          if (event.type === 'result') {
            dispatch({
              type: 'result',
              requestId: event.data.request_id,
              result: event.data.result,
              warnings: event.data.warnings,
              finishedAt: Date.now(),
            })
          } else {
            dispatch({
              type: 'error',
              code: event.data.code,
              message: event.data.message,
              finishedAt: Date.now(),
            })
          }
        })

        // 流正常结束却没有终态：宁可报错，也不要让界面永远转圈
        if (!terminal && mountedRef.current) {
          dispatch({
            type: 'error',
            code: 'no_result',
            message: '连接已结束，但没有收到结果',
            finishedAt: Date.now(),
          })
        }
      } catch (error) {
        if (controller.signal.aborted) {
          if (mountedRef.current) dispatch({ type: 'reset' })
          return
        }
        const message =
          error instanceof HttpError
            ? `请求失败（HTTP ${error.status}）${error.message ? `：${error.message}` : ''}`
            : error instanceof Error
              ? error.message
              : '未知错误'
        if (mountedRef.current) {
          dispatch({
            type: 'error',
            code: 'internal_error',
            message,
            finishedAt: Date.now(),
          })
        }
      }
    },
    [options.transport],
  )

  const cancel = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    dispatch({ type: 'reset' })
  }, [])

  const reset = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    dispatch({ type: 'reset' })
  }, [])

  return { state, ask, cancel, reset }
}
