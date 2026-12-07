/* 工单 store：列表 / 详情 / 状态变更 / 追加（mock 分支贴合 TicketDto） */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { TicketAppendBody, TicketDto, TicketStatusBody } from '@/api/types'
import { mockTickets } from '@/api/mock'
import { ApiClientError } from '@/api/client'
import { appendTicket, fetchTicket, fetchTickets, updateTicketStatus } from '@/api/endpoints'

const USE_MOCK = (import.meta.env.VITE_USE_MOCK ?? 'false').toLowerCase() === 'true'

/** mock 内存副本，使状态变更 / 追加在演示中可见 */
let mockStore: TicketDto[] = [...mockTickets.items]

export const useTicketStore = defineStore('ticket', () => {
  const tickets = ref<TicketDto[]>([])
  const total = ref(0)
  const loading = ref(false)
  const error = ref<string>('')

  function applyMockFilter(incidentId?: string) {
    const filtered = incidentId
      ? mockStore.filter((t) => String(t.incidentId ?? '') === incidentId || t.publicId === incidentId)
      : mockStore
    tickets.value = [...filtered]
    total.value = filtered.length
  }

  async function load(incidentId?: string) {
    loading.value = true
    error.value = ''
    try {
      if (USE_MOCK) {
        applyMockFilter(incidentId)
      } else {
        const page = await fetchTickets(incidentId)
        tickets.value = page.items
        total.value = page.total
      }
    } catch (e) {
      error.value = e instanceof Error ? e.message : '加载工单失败'
    } finally {
      loading.value = false
    }
  }

  /** 状态变更：POST /tickets/{id}/status {to, expectedRevision}；冲突 COMMON-1409 原样抛出 */
  async function changeStatus(id: string, body: TicketStatusBody): Promise<void> {
    if (USE_MOCK) {
      const t = mockStore.find((x) => x.publicId === id)
      if (!t) throw new ApiClientError(404, { code: 'COMMON-0404', message: '工单不存在' })
      if (body.expectedRevision !== t.revision) {
        throw new ApiClientError(409, { code: 'COMMON-1409', message: '他人已更新，请刷新后重试' })
      }
      const idx = mockStore.indexOf(t)
      mockStore[idx] = { ...t, status: body.to, revision: t.revision + 1 }
      applyMockFilter()
      return
    }
    await updateTicketStatus(id, body)
  }

  /** 追加记录：POST /tickets/{id}/append */
  async function append(id: string, body: TicketAppendBody): Promise<void> {
    if (USE_MOCK) {
      const t = mockStore.find((x) => x.publicId === id)
      if (!t) throw new ApiClientError(404, { code: 'COMMON-0404', message: '工单不存在' })
      if (body.expectedRevision !== t.revision) {
        throw new ApiClientError(409, { code: 'COMMON-1409', message: '他人已更新，请刷新后重试' })
      }
      const idx = mockStore.indexOf(t)
      mockStore[idx] = {
        ...t,
        title: `${t.title ?? ''}｜追加：${body.content}`,
        revision: t.revision + 1,
      }
      applyMockFilter()
      return
    }
    await appendTicket(id, body)
  }

  /** 拉取单条刷新（冲突后重新加载用）：GET /tickets/{ref}，同时带出 updates 流水 */
  async function refreshOne(id: string): Promise<void> {
    if (USE_MOCK) {
      applyMockFilter()
      return
    }
    const one = await fetchTicket(id)
    const idx = tickets.value.findIndex((t) => t.publicId === id || String(t.workOrderId) === id)
    if (idx >= 0) tickets.value[idx] = { ...tickets.value[idx], ...one }
  }

  return { tickets, total, loading, error, load, changeStatus, append, refreshOne }
})
