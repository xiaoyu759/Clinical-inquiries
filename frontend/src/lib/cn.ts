/** 极简 className 拼装：够用就好，不引 classnames 依赖 */
export function cn(
  ...parts: Array<string | false | null | undefined>
): string {
  return parts.filter(Boolean).join(' ')
}
