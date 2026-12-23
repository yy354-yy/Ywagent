/* 全局操作反馈 toast（玻璃质感 · 右上角堆叠）。
 * - 成功类确认：2.5s 自动消失（信息亦可在操作对象上看到）；
 * - 错误类：停留 6s 后自动消失（比成功提示久，便于看清原因），也可随时手动关闭。
 */
import { defineStore } from 'pinia'

export type ToastKind = 'success' | 'error'
export type ToastItem = { id: number; kind: ToastKind; text: string }

/** 成功提示停留时长（毫秒） */
export const TOAST_SUCCESS_MS = 2500
/** 错误提示停留时长（毫秒）：比成功更久，但仍自动消失，避免长期挂在页面上 */
export const TOAST_ERROR_MS = 6000

let seq = 0

export const useToastStore = defineStore('toast', {
  state: () => ({ items: [] as ToastItem[] }),
  actions: {
    push(kind: ToastKind, text: string, durationMs = kind === 'error' ? TOAST_ERROR_MS : TOAST_SUCCESS_MS): void {
      const id = ++seq
      this.items.push({ id, kind, text })
      if (this.items.length > 5) this.items.splice(0, this.items.length - 5)
      if (durationMs > 0) {
        window.setTimeout(() => this.dismiss(id), durationMs)
      }
    },
    success(text: string): void {
      this.push('success', text, TOAST_SUCCESS_MS)
    },
    error(text: string): void {
      this.push('error', text, TOAST_ERROR_MS)
    },
    dismiss(id: number): void {
      this.items = this.items.filter((t) => t.id !== id)
    },
  },
})
