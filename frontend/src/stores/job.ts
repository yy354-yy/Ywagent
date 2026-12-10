/* 任务 store：列表 / 重试 / 取消 / 对账（mock 分支贴合 JobDto） */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { JobDto, JobReconcileBody } from '@/api/types'
import { mockJobs } from '@/api/mock'
import { ApiClientError } from '@/api/client'
import { cancelJob, deleteJob, deleteJobsBatch, fetchJob, fetchJobs, reconcileJob, restoreJob, retryJob } from '@/api/endpoints'

const USE_MOCK = (import.meta.env.VITE_USE_MOCK ?? 'false').toLowerCase() === 'true'

let mockStore: JobDto[] = [...mockJobs.items]

export const useJobStore = defineStore('job', () => {
  const jobs = ref<JobDto[]>([])
  const total = ref(0)
  const page = ref(1)
  const loading = ref(false)
  const error = ref<string>('')

  function applyMock(p = 1) {
    const pageSize = mockJobs.pageSize
    jobs.value = mockStore.slice((p - 1) * pageSize, p * pageSize)
    total.value = mockStore.length
    page.value = p
  }

  async function load(p = 1, deleted = false) {
    loading.value = true
    error.value = ''
    try {
      if (USE_MOCK) {
        applyMock(p)
      } else {
        const result = await fetchJobs(p, deleted, 10)
        jobs.value = result.items
        total.value = result.total
        page.value = result.page
      }
    } catch (e) {
      error.value = e instanceof Error ? e.message : '加载任务失败'
    } finally {
      loading.value = false
    }
  }

  async function retry(id: string): Promise<void> {
    if (USE_MOCK) {
      const j = mockStore.find((x) => String(x.jobId) === id)
      if (!j) throw new ApiClientError(404, { code: 'COMMON-0404', message: '任务不存在' })
      const idx = mockStore.indexOf(j)
      mockStore[idx] = { ...j, status: 'RUNNING', errorSummary: '' }
      applyMock(page.value)
      return
    }
    await retryJob(id)
  }

  async function cancel(id: string): Promise<void> {
    if (USE_MOCK) {
      const j = mockStore.find((x) => String(x.jobId) === id)
      if (!j) throw new ApiClientError(404, { code: 'COMMON-0404', message: '任务不存在' })
      const idx = mockStore.indexOf(j)
      mockStore[idx] = { ...j, status: 'CANCELED' }
      applyMock(page.value)
      return
    }
    await cancelJob(id)
  }

  async function remove(id: string): Promise<void> {
    if (USE_MOCK) {
      mockStore = mockStore.filter((x) => String(x.jobId) !== id)
      applyMock(page.value)
      return
    }
    await deleteJob(Number(id))
  }

  async function removeBatch(ids: number[]): Promise<{ deleted: number[]; rejected: { job_id: number; reason: string }[] }> {
    if (USE_MOCK) {
      mockStore = mockStore.filter((x) => !ids.includes(x.jobId))
      applyMock(page.value)
      return { deleted: ids, rejected: [] }
    }
    return deleteJobsBatch(ids)
  }

  /** 恢复软删除任务（M4-63）：POST /jobs/{id}/restore */
  async function restore(id: string): Promise<void> {
    if (USE_MOCK) {
      applyMock(page.value)
      return
    }
    await restoreJob(Number(id))
  }

  /** 对账：POST /jobs/{id}/reconcile {expectedRevision, conclusion, basis}；冲突 COMMON-1409 原样抛出 */
  async function reconcile(id: string, body: JobReconcileBody): Promise<void> {
    if (USE_MOCK) {
      const j = mockStore.find((x) => String(x.jobId) === id)
      if (!j) throw new ApiClientError(404, { code: 'COMMON-0404', message: '任务不存在' })
      if (body.expectedRevision !== j.revision) {
        throw new ApiClientError(409, { code: 'COMMON-1409', message: '他人已更新，请刷新后重试' })
      }
      const idx = mockStore.indexOf(j)
      mockStore[idx] = { ...j, status: 'SUCCESS', errorSummary: '' }
      applyMock(page.value)
      return
    }
    await reconcileJob(id, body)
  }

  /** 单条刷新（对账冲突后）：GET /jobs/{id} */
  async function refreshOne(id: string): Promise<void> {
    if (USE_MOCK) {
      applyMock(page.value)
      return
    }
    const one = await fetchJob(id)
    const idx = jobs.value.findIndex((j) => String(j.jobId) === id)
    if (idx >= 0) jobs.value[idx] = one
  }

  return { jobs, total, page, loading, error, load, retry, cancel, remove, removeBatch, restore, reconcile, refreshOne }
})
