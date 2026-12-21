import {useState} from 'react'

// 正式入口从行程详情跳转到订单中心时携带的定位订单 ID。
export function useOrderFocus() {
  const [focusOrderId, setFocusOrderId] = useState<string | null>(null)
  function openOrder(orderId: string) {
    setFocusOrderId(orderId)
  }
  function clearOrderFocus() {
    setFocusOrderId(null)
  }
  function consumeOrderFocus() {
    setFocusOrderId(null)
  }
  return {focusOrderId, openOrder, clearOrderFocus, consumeOrderFocus}
}
