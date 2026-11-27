import type { QueryResult } from '../types'
import type { Answer, Turn } from './conversation'
import type { Transport } from './sse'

/**
 * 演示脚本：用 ?demo=1 打开时，前端不回后端，按真实 SSE 的形状回放两段问数。
 * 目的是在没有后端（或评审只看视觉）时也能完整走一遍「流式 → 图/表 → 折叠」。
 * 数据是写死的示例值，卡片上会带「示例数据」标记。
 */
const DEMO_AT = new Date('2026-11-26T16:04:00+08:00').getTime()

const DEPT_RESULT: QueryResult = {
  columns: ['科室', '门诊量'],
  rows: [
    { 科室: '心血管内科', 门诊量: 1246 },
    { 科室: '呼吸内科', 门诊量: 892 },
    { 科室: '消化内科', 门诊量: 748 },
    { 科室: '儿科', 门诊量: 512 },
    { 科室: '骨科', 门诊量: 286 },
    { 科室: '内分泌科', 门诊量: 158 },
  ],
  row_count: 6,
  truncated: false,
}

const EMPTY_RESULT: QueryResult = {
  columns: ['科室', '门诊量'],
  rows: [],
  row_count: 0,
  truncated: false,
}

const DEPT_ANSWER: Answer = {
  result: DEPT_RESULT,
  warnings: [],
  insight: {
    lede: '上个月门诊共 3,842 人次，较上月增长 4.2%，心血管内科占三分之一。',
    kpis: [
      { label: '覆盖科室', value: '6', unit: '个' },
      { label: '较上月', value: '+4.2%', tone: 'up' },
      { label: '日均门诊', value: '128', unit: '人次' },
    ],
  },
  queriedAt: DEMO_AT,
  isDemo: true,
}

const EMPTY_ANSWER: Answer = {
  result: EMPTY_RESULT,
  // 这里故意用后端真实下发的工程文案，用来验证前端的大白话转换规则
  warnings: [
    '未在知识库中匹配到取值「心电图室」，结果可能由模型模糊推断，请核对',
    '查询按模糊匹配「心电」筛选，结果可能包含名称相近但不相关的记录',
  ],
  queriedAt: DEMO_AT - 23 * 60 * 1000,
  isDemo: true,
}

export function demoSeedTurns(): Turn[] {
  return [
    {
      id: 'demo-q1',
      role: 'user',
      text: '统计上个月各科室门诊量，按人次降序',
    },
    {
      id: 'demo-a1',
      role: 'assistant',
      query: '统计上个月各科室门诊量，按人次降序',
      status: 'done',
      stage: '已完成',
      answer: DEPT_ANSWER,
    },
    {
      id: 'demo-q2',
      role: 'user',
      text: '统计心电图室上个月的门诊量',
    },
    {
      id: 'demo-a2',
      role: 'assistant',
      query: '统计心电图室上个月的门诊量',
      status: 'done',
      stage: '已完成',
      answer: EMPTY_ANSWER,
    },
  ]
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'))
      return
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      window.clearTimeout(timer)
      reject(new DOMException('Aborted', 'AbortError'))
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

const PROGRESS_NODES = [
  'extract_keywords',
  'recall_fields',
  'recall_metrics',
  'recall_values',
  'build_context',
  'generate_sql',
  'validate_sql',
  'execute_sql',
] as const

export const demoTransport: Transport = async (query, signal, emit) => {
  const requestId = `demo-${Date.now().toString(36)}`
  const isCardiac = query.includes('心电')

  for (const node of PROGRESS_NODES) {
    await sleep(160 + Math.random() * 180, signal)
    emit({
      type: 'progress',
      data: {
        request_id: requestId,
        node,
        status: 'succeeded',
        message: '',
      },
    })
  }

  await sleep(320, signal)

  if (isCardiac) {
    emit({
      type: 'result',
      data: {
        request_id: requestId,
        result: EMPTY_RESULT,
        warnings: EMPTY_ANSWER.warnings,
      },
    })
    return
  }

  emit({
    type: 'result',
    data: {
      request_id: requestId,
      result: DEPT_RESULT,
      warnings: [],
    },
  })
}

export { DEPT_ANSWER as DEMO_DEPT_ANSWER, EMPTY_ANSWER as DEMO_EMPTY_ANSWER }
