import type { NodeName, NodeStatus } from '../types'

/* ==========================================================================
   进度文案：节点名对业务人员毫无意义，这里换成一句人话
   ========================================================================== */
const STAGE_TEXT: Record<NodeName, string> = {
  extract_keywords: '正在理解你的问题',
  recall_fields: '正在检索相关数据',
  recall_metrics: '正在匹配指标口径',
  recall_values: '正在核对数据范围',
  build_context: '正在整理查询依据',
  generate_sql: '正在生成查询',
  validate_sql: '正在校验查询',
  fix_sql: '正在修正查询',
  execute_sql: '正在读取数据',
}

export function stageText(node: NodeName, status: NodeStatus): string {
  if (status === 'failed') return '这一步没有通过，正在处理'
  return STAGE_TEXT[node]
}

/* ==========================================================================
   告警文案：已由后端直接下发业务人话（后端最清楚当前告警的上下文）。
   这里只做去重与截断提示，**不要再加正则翻译**——
   宽匹配（如 /模糊匹配|模糊推断/）会把带具体取值的整句替换成通用话术，
   结果是「心电图室」这种关键信息被吞掉，比不翻译更糟。
   ========================================================================== */
export function toPlainWarnings(
  raw: string[],
  options: { truncated?: boolean } = {},
): string[] {
  const output: string[] = []

  for (const item of raw) {
    const source = item.trim()
    if (!source) continue
    if (!output.includes(source)) output.push(source)
  }

  if (options.truncated) {
    const text = '结果较多，仅展示了前 1000 行，建议收窄时间范围。'
    if (!output.includes(text)) output.push(text)
  }

  return output.slice(0, 4)
}

/* ==========================================================================
   错误：给业务人员看的标题与下一步，原始 message 只作为补充说明
   ========================================================================== */
export function errorCopy(code: string): { title: string; hint: string } {
  switch (code) {
    case 'timeout':
      return {
        title: '这次查询用时过长，已经停下了',
        hint: '可以把时间范围缩短一点，或者把问题问得更具体。',
      }
    case 'query_failed':
      return {
        title: '这个问题没有查成功',
        hint: '换个说法再试一次；如果一直失败，请联系数据管理科。',
      }
    case 'no_result':
      return {
        title: '没有拿到查询结果',
        hint: '请重试一次，或者换一个问题。',
      }
    default:
      return {
        title: '数据服务暂时不可用',
        hint: '稍等片刻再试；反复失败请联系数据管理科。',
      }
  }
}

/** 空结果时的一键放宽：把「上个月」换成「近 3 个月」，没有时间词就追加一句 */
export function relaxQuery(query: string): string {
  const relaxed = query.replace(/上个月|上月|本月|上一个月/g, '近 3 个月')
  return relaxed === query ? `${query}，时间放宽到近 3 个月` : relaxed
}

export function formatTime(timestamp: number | null): string {
  if (!timestamp) return '—'
  const date = new Date(timestamp)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`
}
