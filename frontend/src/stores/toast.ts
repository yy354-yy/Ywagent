/* 全局操作反馈 toast（玻璃质感 · 右上角堆叠）。
 * 规范（ui-ux-pro-max ux/Feedback）：
 * - 成功类确认：2.5s 自动消失（信息亦可在操作对象上看到）；
 * - 错误类：持久显示，由用户关闭（避免定时消失导致看不全）。
 */
import { defineStore } from 'pinia'

export type ToastKind = 'success' | 'error'
export type ToastItem = { id: number; kind: ToastKind; text: string }

let seq = 0

export const useToastStore = defineStore('toast', {
  state: () => ({ items: [] as ToastItem[] }),
  actions: {
    push(kind: ToastKind, text: string, durationMs = 2500): void {
      const id = ++seq
      this.items.push({ id, kind, text })
      if (this.items.length > 5) this.items.splice(0, this.items.length - 5)
      if (kind === 'success') {
        window.setTimeout(() => this.dismiss(id), durationMs)
      }
    },
    success(text: string): void {
      this.push('success', text)
    },
    error(text: string): void {
      this.push('error', text, 0) // 错误持久，用户手动关闭
    },
    dismiss(id: number): void {
      this.items = this.items.filter((t) => t.id !== id)
    },
  },
})
