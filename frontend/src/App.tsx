import { useCallback, useEffect, useRef, useState } from 'react'
import { AnswerCard } from './components/AnswerCard'
import { ChatLayout } from './components/ChatLayout'
import { Composer } from './components/Composer'
import { ErrorNotice } from './components/ErrorNotice'
import { LoadingState } from './components/LoadingState'
import { MessageBubble } from './components/MessageBubble'
import { TopBar } from './components/TopBar'
import { useHistory } from './hooks/useHistory'
import { useQuerySSE } from './hooks/useQuerySSE'
import { useTheme } from './hooks/useTheme'
import type { AssistantTurn, Turn } from './lib/conversation'
import { makeId } from './lib/conversation'
import { relaxQuery } from './lib/copy'
import { demoSeedTurns, demoTransport } from './lib/demo'

const SUGGESTIONS = [
  '上月各科室门诊量',
  '心电图室上月门诊量',
  '近 30 天平均住院日',
]

// ?demo=1 用脚本回放，不依赖后端；正常打开走真实 SSE
// ?ask=统计上个月门诊量 可在打开页面时自动发问（联调/截图用）
const params = new URLSearchParams(window.location.search)
const DEMO_MODE = params.get('demo') === '1'
const AUTO_ASK = params.get('ask')

const CARD_SHELL =
  'mb-4 rounded-card bg-card p-6 shadow-card dark:ring-1 dark:ring-line max-[720px]:p-4'

export function App() {
  const { theme, toggle } = useTheme()
  const { state, ask, cancel } = useQuerySSE(
    DEMO_MODE ? { transport: demoTransport } : undefined,
  )

  const [turns, setTurns] = useState<Turn[]>(() =>
    DEMO_MODE ? demoSeedTurns() : [],
  )
  const [input, setInput] = useState('')
  const activeIdRef = useRef<string | null>(null)

  const { items: history, record, clear: clearHistory } = useHistory()
  // 同一条回答只记一次：state 会多次变化导致下面 effect 重跑
  const recordedRef = useRef<Set<string>>(new Set())

  const streaming = state.status === 'streaming'

  // 成功拿到结果才写历史——中途失败/取消的不值得留在列表里
  useEffect(() => {
    if (DEMO_MODE) return
    for (const turn of turns) {
      if (turn.role !== 'assistant' || turn.status !== 'done' || !turn.answer) continue
      if (recordedRef.current.has(turn.id)) continue
      recordedRef.current.add(turn.id)
      record(turn.query)
    }
  }, [turns, record])

  // 把流的实时状态写回当前这条回答，turns 始终是渲染的唯一数据源
  useEffect(() => {
    const id = activeIdRef.current
    if (!id) return

    // idle 只会在「请求被中止」时出现（点停止 / 开发期组件重挂载）。
    // 此时必须撤掉半截回答，否则界面会永久停在加载态。
    if (state.status === 'idle') {
      activeIdRef.current = null
      setTurns((previous) =>
        previous.filter(
          (turn) => !(turn.id === id && turn.role === 'assistant' && !turn.answer),
        ),
      )
      return
    }

    setTurns((previous) =>
      previous.map((turn) => {
        if (turn.id !== id || turn.role !== 'assistant') return turn

        return {
          ...turn,
          status:
            state.status === 'streaming'
              ? 'streaming'
              : state.status === 'error'
                ? 'error'
                : 'done',
          stage: state.stage || turn.stage,
          error: state.error ?? undefined,
          answer: state.result
            ? {
                result: state.result,
                warnings: state.warnings,
                queriedAt: state.finishedAt ?? Date.now(),
                isDemo: DEMO_MODE,
              }
            : turn.answer,
        }
      }),
    )
  }, [state])

  const send = useCallback(
    (raw: string) => {
      const query = raw.trim()
      if (!query || streaming) return

      const answerId = makeId()
      activeIdRef.current = answerId

      setTurns((previous) => [
        ...previous,
        { id: makeId(), role: 'user', text: query },
        {
          id: answerId,
          role: 'assistant',
          query,
          status: 'streaming',
          stage: '正在理解你的问题',
        },
      ])
      setInput('')
      void ask(query)
    },
    [ask, streaming],
  )

  const stop = useCallback(() => {
    const id = activeIdRef.current
    activeIdRef.current = null
    cancel()
    if (!id) return
    // 已经把结果拿回来的就保留，半截的就撤掉
    setTurns((previous) =>
      previous.filter(
        (turn) => !(turn.id === id && turn.role === 'assistant' && !turn.answer),
      ),
    )
  }, [cancel])

  const retry = useCallback(
    (turn: AssistantTurn) => {
      setTurns((previous) => previous.filter((item) => item.id !== turn.id))
      send(turn.query)
    },
    [send],
  )

  /** 点历史条目：填回输入框并聚焦，光标落到末尾，用户可直接回车 */
  const fillInput = useCallback((question: string) => {
    setInput(question)
    window.requestAnimationFrame(() => {
      const element = document.getElementById('ask')
      if (!(element instanceof HTMLTextAreaElement)) return
      element.focus()
      element.setSelectionRange(question.length, question.length)
    })
  }, [])

  /** 点历史条目的「重问」：空闲就直接跑，正在回答时退化成填充 */
  const reask = useCallback(
    (question: string) => {
      if (streaming) {
        fillInput(question)
        return
      }
      send(question)
    },
    [fillInput, send, streaming],
  )

  // 自动发问只跑一次。刻意放到 setTimeout(0)：StrictMode 会「挂载→卸载→再挂载」，
  // 首轮 effect 里直接发问会被紧接着的清理函数 abort 掉，界面上就只剩半截加载态。
  const autoAskedRef = useRef(false)
  useEffect(() => {
    if (!AUTO_ASK) return
    const timer = window.setTimeout(() => {
      if (autoAskedRef.current) return
      autoAskedRef.current = true
      send(AUTO_ASK)
    }, 0)
    return () => window.clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const watch = `${turns.length}-${state.status}-${state.stage}`

  return (
    <ChatLayout
      watch={watch}
      header={
        <TopBar
          statusText="今日数据已就绪"
          statusHint="数据更新于 5 分钟前"
          theme={theme}
          onToggleTheme={toggle}
          history={history}
          onPickHistory={fillInput}
          onAskHistory={reask}
          onClearHistory={clearHistory}
        />
      }
      composer={
        <Composer
          value={input}
          onChange={setInput}
          onSubmit={() => send(input)}
          onCancel={stop}
          streaming={streaming}
          suggestions={SUGGESTIONS}
        />
      }
    >
      <div className="mb-5 flex items-center gap-3 text-[11.5px] tracking-[0.08em] text-ink-4">
        <span className="h-px flex-1 bg-line-soft" />
        <span>今天</span>
        <span className="h-px flex-1 bg-line-soft" />
      </div>

      {turns.length === 0 && <Welcome />}

      {turns.map((turn) => {
        if (turn.role === 'user') {
          return (
            <MessageBubble key={turn.id}>
              <p>{turn.text}</p>
            </MessageBubble>
          )
        }

        if (turn.status === 'streaming' && !turn.answer) {
          return (
            <div key={turn.id} className={CARD_SHELL}>
              <LoadingState stage={turn.stage} />
            </div>
          )
        }

        if (turn.status === 'error' && turn.error) {
          return (
            <div key={turn.id} className="mb-4">
              <ErrorNotice
                code={turn.error.code}
                message={turn.error.message}
                onRetry={() => retry(turn)}
              />
            </div>
          )
        }

        if (turn.answer) {
          return (
            <AnswerCard
              key={turn.id}
              answer={turn.answer}
              onRelax={() => send(relaxQuery(turn.query))}
            />
          )
        }

        return null
      })}
    </ChatLayout>
  )
}

function Welcome() {
  return (
    <div className="flex flex-1 flex-col items-center justify-center pb-24 text-center">
      <h2 className="text-[22px] font-semibold tracking-[0.01em]">
        今天想看点数据？
      </h2>
      <p className="mt-2 text-[14px] text-ink-3">
        用一句话问，比如「上个月各科室门诊量」。
      </p>
    </div>
  )
}
