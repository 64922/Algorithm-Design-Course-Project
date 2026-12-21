// 画布与对比协议共用的严格 JSON 解析基础：拒绝未知字段、损坏数字与非法枚举。
import {ApiError} from './conversations'

export type JsonObject = Record<string, unknown>

export function invalid(message = '服务返回画布数据格式不正确，请稍后重试'): ApiError {
  return new ApiError(message, 0, 'INVALID_RESPONSE', true)
}

export function obj(value: unknown, label = '画布'): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw invalid(`服务返回${label}格式不正确，请稍后重试`)
  }
  return value as JsonObject
}

export function keys(value: JsonObject, allowed: readonly string[], label: string): void {
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) throw invalid(`服务返回${label}包含未知字段 ${key}`)
  }
}

export function str(value: unknown, label: string): string {
  if (typeof value !== 'string') throw invalid(`服务返回字段 ${label} 格式不正确`)
  return value
}

export function nstr(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return str(value, label)
}

export function bool(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') throw invalid(`服务返回字段 ${label} 格式不正确`)
  return value
}

export function arr(value: unknown, label: string): unknown[] {
  if (!Array.isArray(value)) throw invalid(`服务返回字段 ${label} 格式不正确`)
  return value
}

export function num(
  value: unknown,
  label: string,
  min = -Infinity,
  max = Infinity,
): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max) {
    throw invalid(`服务返回字段 ${label} 格式不正确`)
  }
  return value
}

export function int(value: unknown, label: string, min = -Infinity): number {
  const parsed = num(value, label, min)
  if (!Number.isInteger(parsed)) throw invalid(`服务返回字段 ${label} 格式不正确`)
  return parsed
}

export function nint(value: unknown, label: string, min = -Infinity): number | null {
  if (value === null || value === undefined) return null
  return int(value, label, min)
}

export function oneOf<T extends string>(
  value: unknown,
  values: readonly T[],
  label: string,
): T {
  const text = str(value, label)
  if (!values.includes(text as T)) throw invalid(`服务返回字段 ${label} 枚举不合法`)
  return text as T
}
