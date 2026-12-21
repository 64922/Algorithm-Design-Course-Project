// 正式行程与票面共用的本地时间格式化（Asia/Shanghai）。
const dateFmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})
const timeFmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false,
})

export function localDate(iso: string) {
  return dateFmt.format(new Date(iso))
}
export function localClock(iso: string) {
  return timeFmt.format(new Date(iso))
}
export function dayDiff(fromIso: string, toIso: string) {
  return Math.round((Date.parse(localDate(toIso)) - Date.parse(localDate(fromIso))) / 86400000)
}
export function queryTime(iso: string) {
  return `${localDate(iso)} ${localClock(iso)}`
}
