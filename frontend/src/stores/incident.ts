import { defineStore } from 'pinia'
import { ref } from 'vue'
import type {
  IncidentDetail,
  IncidentListItem,
  IncidentRecordDto,
  PageResult,
  ReviewSubmitBody,
  DispositionRow,
  TimelineEntry,
} from '@/api/types'
import { mockIncidentDetail } from '@/api/mock'
import { mockIncidentList, mockIncidentRecord } from '@/api/mock'
import { ApiClientError } from '@/api/client'
import { INCIDENT_EPISODE_STATUS_LABELS, labelOf } from '@/utils/labels'
import { fetchIncident, fetchIncidents, submitReview as apiSubmitReview } from '@/api/endpoints'

const USE_MOCK = (import.meta.env.VITE_USE_MOCK ?? 'false').toLowerCase() === 'true'

/* ---------- DTO → 视图模型映射 ---------- */
function severityTone(s: string): 'critical' | 'warning' | 'ok' | 'neutral' {
  if (s === 'CRITICAL' || s === 'HIGH') return 'critical'
  if (s === 'MEDIUM') return 'warning'
  return 'neutral'
}

function statusTone(s: string): 'ok' | 'warn' | 'sev' | 'na' {
  if (['CLOSED', 'RECOVERED', 'AUTO_CLOSED', 'DONE', 'CONFIRMED_RECOVERY', 'MATCHED', 'SUCCESS'].includes(s)) return 'ok'
  if (['ACTIVE', 'RECOVERING', 'PROCESSING', 'PENDING', 'EXTERNAL_OPEN', 'RUNNING'].includes(s)) return 'warn'
  if (['FAILED', 'MISMATCH'].includes(s)) return 'sev'
  return 'na'
}

function recordToDetail(dto: IncidentRecordDto): IncidentDetail {
  const episodes = dto.episodes ?? []
  const reviews = dto.reviews ?? []
  const timeline: TimelineEntry[] = []
  for (const ep of episodes) {
    const no = ep.episodeNo ?? ep.publicId ?? (ep.episodeId ? `EP-${ep.episodeId}` : 'EP')
    const started = ep.startedAt ?? ep.firstTriggeredAt ?? ''
    const ended = ep.endedAt ?? ep.recoveredAt ?? null
    const note = ep.note ?? ep.alertType ?? ''
    timeline.push({
      time: started ? started.slice(11) || started : '—',
      text: `告警发作 ${no}`,
      sub: `${note || '告警'} · ${labelOf(INCIDENT_EPISODE_STATUS_LABELS, ep.status)}`,
      state: ep.status === 'RECOVERING' ? 'run' : 'warn',
    })
    if (ended) {
      timeline.push({
        time: ended.slice(11) || ended,
        text: '发作结束',
        sub: `episode ${no} 关闭`,
        state: 'normal',
      })
    }
  }
  for (const rv of reviews) {
    const created = rv.createdAt ?? ''
    timeline.push({
      time: created ? created.slice(11) || created : '—',
      text: `人工复核（${rv.reviewer}）`,
      sub: rv.actualRootCause,
      state: 'normal',
    })
  }
  timeline.sort((a, b) => a.time.localeCompare(b.time))

  const dispositions: DispositionRow[] = (dto.dispositions ?? []).map((d) => ({
    type: d.type,
    ruleCode: d.ruleCode ?? null,
    status: d.status ?? 'UNKNOWN',
    reason: d.reason ?? null,
    channels: d.channels ?? null,
  }))
  const latestReview = reviews[reviews.length - 1]
  const scope = [dto.business, dto.environment].filter((x): x is string => Boolean(x)).join(' / ')
  return {
    id: dto.bizNo || dto.id || '',
    title: dto.title,
    severity: dto.severity ?? '—',
    status: dto.status,
    statusRemain: dto.statusRemain ?? '',
    impact: dto.impact ?? (scope || '—'),
    asset: dto.asset ?? '—',
    triggeredAt: dto.occurredAt ?? dto.firstAlertAt ?? '—',
    timeline,
    rca: {
      conclusion: latestReview?.actualRootCause ?? '尚未生成根因分析。你可以直接完成人工复核，把实际根因、依据和处置结果记录下来。',
      verdict: latestReview?.actualRootCause ?? '尚无根因结论',
      evidenceLevel: latestReview ? '人工复核' : '未分析',
      items: [],
      rule: '—',
      analysisRun: latestReview ? `复核 ${latestReview.reviewer}` : '',
    },
    dispositions,
    episodes: episodes.map((ep) => {
      const ended = ep.endedAt ?? ep.recoveredAt ?? null
      return {
        episodeNo: ep.episodeNo ?? ep.publicId ?? (ep.episodeId ? `EP-${ep.episodeId}` : 'EP'),
        start: (ep.startedAt ?? ep.firstTriggeredAt) || '—',
        end: ended ?? '—',
        duration: ended ? '已结束' : '进行中',
        state: { text: ep.status, tone: statusTone(ep.status) },
        note: ep.note ?? ep.alertType ?? '',
      }
    }),
    topology: { nodes: [], edges: [] },
    reviewNote: latestReview
      ? `最近复核（${latestReview.reviewer} · ${latestReview.createdAt ?? '—'}）：${latestReview.basis ?? '—'}；处置：${latestReview.disposalResult ?? '—'}`
      : '尚无人工复核记录，请在确认恢复前完成复核。',
    auditNote: '全部时间线与处置动作均已记录操作人与时间戳；对外通知以渠道回执为准。',
  }
}

export const useIncidentStore = defineStore('incident', () => {
  const current = ref<IncidentDetail | null>(null)
  /** 详情 DTO 原始数据（expectedRevision / episodes / reviews 供复核表单与发作表使用） */
  const record = ref<IncidentRecordDto | null>(null)
  const list = ref<PageResult<IncidentListItem> | null>(null)
  const loading = ref(false)
  const error = ref<string>('')

  function loadMock(id: string) {
    record.value = { ...mockIncidentRecord, bizNo: id }
    current.value = { ...mockIncidentDetail, id }
  }

  /** 列表：GET /api/v1/incidents?status=&business=&page=&page_size= */
  async function loadList(params: { status?: string; business?: string; page?: number; pageSize?: number }) {
    loading.value = true
    error.value = ''
    try {
      if (USE_MOCK) {
        // mock：按状态简单过滤演示数据
        const filtered = mockIncidentList.items.filter(
          (it) => (!params.status || it.status === params.status) && (!params.business || it.business === params.business),
        )
        const page = params.page ?? 1
        const pageSize = params.pageSize ?? 20
        list.value = {
          items: filtered.slice((page - 1) * pageSize, page * pageSize),
          total: filtered.length,
          page,
          pageSize,
        }
      } else {
        list.value = await fetchIncidents(params)
      }
    } catch (e) {
      error.value = e instanceof Error ? e.message : '加载事件列表失败'
    } finally {
      loading.value = false
    }
  }

  /** 详情：GET /api/v1/incidents/{id}（含 episodes、状态、复核记录） */
  async function load(id: string) {
    loading.value = true
    error.value = ''
    try {
      if (USE_MOCK) {
        loadMock(id)
      } else {
        record.value = await fetchIncident(id)
        current.value = recordToDetail(record.value)
      }
    } catch (e) {
      error.value = e instanceof Error ? e.message : '加载事件详情失败'
    } finally {
      loading.value = false
    }
  }

  /** 复核提交：POST /api/v1/incidents/{id}/reviews；冲突 COMMON-1409 由调用方按错误码处理 */
  async function submitReview(id: string, body: ReviewSubmitBody): Promise<void> {
    if (USE_MOCK) {
      // mock：expectedRevision 不等于当前值时模拟 409 冲突
      if (record.value && body.expectedRevision !== record.value.expectedRevision) {
        throw new ApiClientError(409, {
          code: 'COMMON-1409',
          message: '他人已更新，请刷新后重试',
        })
      }
      if (record.value) {
        record.value = {
          ...record.value,
          expectedRevision: (record.value.expectedRevision ?? 0) + 1,
          reviews: [
            ...record.value.reviews,
            {
              id: `REV-MOCK-${Date.now().toString(36)}`,
              reviewer: '演示值班工程师',
              actualRootCause: body.actualRootCause,
              basis: body.basis,
              disposalResult: body.disposalResult,
              createdAt: new Date().toLocaleString('sv-SE'),
            },
          ],
        }
        current.value = recordToDetail(record.value)
      }
      return
    }
    await apiSubmitReview(id, body)
  }

  return { current, record, list, loading, error, loadMock, load, loadList, submitReview }
})
