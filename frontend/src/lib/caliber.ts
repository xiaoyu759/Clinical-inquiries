import { formatTime } from './copy'

export interface CaliberInfo {
  source: string
  definition: string
  updatedAt: string
  /** 口径接口未接入前为 true，界面上会挂一个「口径示例」小标签 */
  isPlaceholder: boolean
}

/**
 * 口径占位数据。
 *
 * 后端 result 里暂时没有口径字段，这里先写死演示值；
 * 接入指标字典后，把 buildCaliber 换成读接口即可，组件不用动。
 */
const PLACEHOLDER = {
  source: '本次数据提取自「门诊就诊明细表」',
  definition: '门诊量 = 按就诊人次统计，包含已退号记录',
}

export function buildCaliber(queriedAt: number | null): CaliberInfo {
  return {
    ...PLACEHOLDER,
    updatedAt: formatTime(queriedAt),
    isPlaceholder: true,
  }
}
