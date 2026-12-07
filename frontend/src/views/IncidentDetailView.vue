<script setup lang="ts">
/* M1-FE-01 · 事件详情页（详情模板实装）：
 * 头部（标题 / 严重度 / 状态 StatusTag / 操作：确认恢复 · 转入对话 · 复核）
 * 左侧发作时间线（Timeline 复用）｜右侧根因结论与证据清单（RcaPanel 复用）
 * 下方工单表 TicketTable / 发作表 EpisodeTable / 复核说明
 * 数据：incident store 加载；mock 分支用演示数据（对照 设计图/dev-详情页.png） */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppIcon from '@/components/icons/AppIcon.vue'
import DetailPageTemplate from '@/views/templates/DetailPageTemplate.vue'
import Timeline from '@/components/detail/Timeline.vue'
import RcaPanel from '@/components/detail/RcaPanel.vue'
import TopologySvg from '@/components/detail/TopologySvg.vue'
import TicketTable from '@/components/detail/TicketTable.vue'
import EpisodeTable from '@/components/detail/EpisodeTable.vue'
import ReviewDrawer from '@/components/detail/ReviewDrawer.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { INCIDENT_EPISODE_STATUS_LABELS, INCIDENT_STATUS_LABELS, SEVERITY_LABELS, labelOf } from '@/utils/labels'
import { ApiClientError } from '@/api/client'
import { fetchIncidentRows, mergeIncident, splitIncident } from '@/api/endpoints'
import { useIncidentStore } from '@/stores/incident'
import { useTicketStore } from '@/stores/ticket'
import type { IncidentListRowDto, TicketRow } from '@/api/types'

const route = useRoute()
const router = useRouter()
const incident = useIncidentStore()
const tickets = useTicketStore()

const reviewOpen = ref(false)
const detailId = computed(() => String(route.params.id))

function severityTone(s: string): 'critical' | 'warning' | 'ok' | 'neutral' {
  if (s === 'CRITICAL' || s === 'HIGH') return 'critical'
  if (s === 'MEDIUM') return 'warning'
  return 'neutral'
}
function statusTone(s: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (['CLOSED', 'AUTO_CLOSED', 'CONFIRMED_RECOVERY'].includes(s)) return 'ok'
  if (['RECOVERING', 'PROCESSING'].includes(s)) return 'warning'
  if (['FAILED'].includes(s)) return 'critical'
  return 'neutral'
}

function load(): void {
  void incident.load(detailId.value)
  // 关联工单：真实模式 GET /tickets?incident_id=；mock 分支按事件过滤
  void tickets.load(detailId.value)
}

onMounted(load)

function goChat(): void {
  void router.push('/')
}

function confirmRecovery(): void {
  // 确认恢复经复核表单提交（携带 actualRootCause / basis / disposalResult + expected_revision）
  reviewOpen.value = true
}

/* ---------- 人工合并 / 拆分（M1-IN-05） ---------- */
const mergeOpen = ref(false)
const splitOpen = ref(false)
const mergeTargets = ref<IncidentListRowDto[]>([])
const mergeTargetId = ref('')
const mergeReason = ref('')
const splitReason = ref('')
const splitSelected = ref<number[]>([])
const acting = ref(false)
const actionError = ref('')
const actionNotice = ref('')

const expectedRevision = computed(
  () => incident.record?.revision ?? incident.record?.expectedRevision ?? 0,
)
const splitCandidates = computed(() =>
  (incident.record?.episodes ?? []).filter(
    (ep): ep is typeof ep & { incidentAlertId: number } => typeof ep.incidentAlertId === 'number',
  ),
)
const canSplit = computed(() => splitCandidates.value.length > 1)

function opError(e: unknown): string {
  if (e instanceof ApiClientError) {
    if (e.code === 'COMMON-1409') return '他人已更新，请刷新后重试'
    if (e.code === 'INC-1003') {
      const reason = (e.details as Record<string, unknown> | undefined)?.reason
      return `操作不被允许：${String(reason ?? e.message)}`
    }
    return e.message
  }
  return e instanceof Error ? e.message : '操作失败'
}

async function openMerge(): Promise<void> {
  mergeOpen.value = true
  mergeTargetId.value = ''
  mergeReason.value = ''
  actionError.value = ''
  actionNotice.value = ''
  try {
    const page = await fetchIncidentRows(1, 100)
    const self = incident.record?.publicId ?? ''
    mergeTargets.value = page.items.filter(
      (it) => it.publicId !== self && !['MERGED', 'CLOSED'].includes(it.status),
    )
  } catch (e) {
    actionError.value = opError(e)
  }
}

async function submitMerge(): Promise<void> {
  actionError.value = ''
  if (!mergeTargetId.value) {
    actionError.value = '请选择目标事件'
    return
  }
  if (!mergeReason.value.trim()) {
    actionError.value = '请填写合并原因'
    return
  }
  if (expectedRevision.value < 1) {
    actionError.value = '缺少事件修订号，请刷新后重试'
    return
  }
  acting.value = true
  try {
    await mergeIncident(detailId.value, {
      targetIncidentId: mergeTargetId.value,
      reason: mergeReason.value.trim(),
      expectedRevision: expectedRevision.value,
    })
    mergeOpen.value = false
    actionNotice.value = '已合并到目标事件，当前事件进入 MERGED。'
    load()
  } catch (e) {
    actionError.value = opError(e)
  } finally {
    acting.value = false
  }
}

function openSplit(): void {
  splitOpen.value = true
  splitSelected.value = []
  splitReason.value = ''
  actionError.value = ''
  actionNotice.value = ''
}

function toggleSplit(id: number): void {
  const idx = splitSelected.value.indexOf(id)
  if (idx >= 0) splitSelected.value.splice(idx, 1)
  else splitSelected.value.push(id)
}

async function submitSplit(): Promise<void> {
  actionError.value = ''
  if (splitSelected.value.length === 0) {
    actionError.value = '请选择要迁出的发作'
    return
  }
  if (splitSelected.value.length >= splitCandidates.value.length) {
    actionError.value = '不能拆分全部发作，至少保留一条'
    return
  }
  if (!splitReason.value.trim()) {
    actionError.value = '请填写拆分原因'
    return
  }
  if (expectedRevision.value < 1) {
    actionError.value = '缺少事件修订号，请刷新后重试'
    return
  }
  acting.value = true
  try {
    await splitIncident(detailId.value, {
      incidentAlertIds: [...splitSelected.value],
      reason: splitReason.value.trim(),
      expectedRevision: expectedRevision.value,
    })
    splitOpen.value = false
    actionNotice.value = '已拆分为新事件，原事件保留其余发作。'
    load()
  } catch (e) {
    actionError.value = opError(e)
  } finally {
    acting.value = false
  }
}

/* 工单表数据源：优先 tickets store（真实模式 /tickets?incident_id=），回退详情内嵌工单（mock） */
const TICKET_STATUS_TEXT: Record<string, string> = {
  CREATED: '已创建', PENDING_ASSIGN: '待派单', PROCESSING: '处理中',
  RESOLVED: '已解决', CLOSED: '已关闭', CANCELED: '已取消',
}
function tTone(s: string): 'ok' | 'warn' | 'na' {
  if (['CLOSED', 'RESOLVED', 'MATCHED'].includes(s)) return 'ok'
  if (['CREATED', 'PENDING_ASSIGN', 'PROCESSING'].includes(s)) return 'warn'
  return 'na'
}
const ticketRows = computed<TicketRow[]>(() => {
  if (tickets.tickets.length > 0) {
    return tickets.tickets.map((t) => ({
      type: t.channel === 'HTTP' ? '外部通道' : '平台工单',
      no: t.publicId,
      system: t.targetCode ?? '—',
      status: { text: TICKET_STATUS_TEXT[t.status] ?? t.status, tone: tTone(t.status) },
      reconcile: { text: t.externalNo ? `外部 ${t.externalNo}` : '—', tone: tTone(t.externalStatus ?? 'NA') },
      note: t.title ?? '—',
    }))
  }
  return incident.current?.tickets ?? []
})
</script>

<template>
  <div class="detail-page-wrap">
      <ErrorState v-if="incident.error && !incident.current" :text="incident.error" @retry="load" />
      <DetailPageTemplate
        v-else-if="incident.current"
        kicker="事件详情 · INCIDENT"
        :title="incident.current.title"
        :meta="`${incident.current.id} · 业务 ${incident.record?.business ?? '—'} · 资产 ${incident.current.asset} · 触发 ${incident.current.triggeredAt}`"
      >
        <template #tags>
          <StatusTag :tone="severityTone(incident.current.severity)" :text="labelOf(SEVERITY_LABELS, incident.current.severity)" />
          <StatusTag
            :tone="statusTone(incident.current.status)"
            :text="incident.current.statusRemain
              ? `${labelOf(INCIDENT_STATUS_LABELS, incident.current.status)}（确认窗剩 ${incident.current.statusRemain}）`
              : labelOf(INCIDENT_STATUS_LABELS, incident.current.status)"
          />
          <span class="impact-line">影响范围 {{ incident.current.impact }}</span>
        </template>
        <template #actions>
          <BaseButton
            v-if="!['CLOSED', 'MERGED'].includes(incident.current.status)"
            @click="openMerge"
          ><AppIcon name="git" :size="13" />合并</BaseButton>
          <BaseButton
            v-if="canSplit && !['CLOSED', 'MERGED'].includes(incident.current.status)"
            @click="openSplit"
          ><AppIcon name="git" :size="13" />拆分</BaseButton>
          <BaseButton @click="reviewOpen = true"><AppIcon name="refresh" :size="13" />复核</BaseButton>
          <BaseButton @click="goChat"><AppIcon name="chat" :size="13" />转入对话</BaseButton>
          <BaseButton type="primary" @click="confirmRecovery"><AppIcon name="check" :size="13" />确认恢复</BaseButton>
        </template>

        <template #left>
          <h2 class="sec">事件时间线<span class="n">{{ incident.current.timeline.length }} 条 · 含告警归并与建单</span></h2>
          <Timeline :entries="incident.current.timeline" />
        </template>

        <template #right>
          <h2 class="sec">根因结论</h2>
          <RcaPanel :rca="incident.current.rca" @review="reviewOpen = true" />
        </template>

        <template #below>
          <section v-if="incident.current.topology.nodes.length > 0" class="below-sec">
            <h2 class="sec">依赖拓扑<span class="n">单色系 · 状态点标注受限深</span></h2>
            <TopologySvg :topo="incident.current.topology" />
          </section>

          <section class="below-sec">
            <h2 class="sec">关联工单<span class="n">主单 / 外部单 / 追加记录 / 对账</span></h2>
            <TicketTable :rows="ticketRows" />
          </section>

          <section class="below-sec">
            <h2 class="sec">发作记录<span class="n">episode 归并视图</span></h2>
            <EpisodeTable :rows="incident.current.episodes" />
          </section>

          <section class="below-sec review">
            <p><b>复核说明</b>{{ incident.current.reviewNote }}</p>
            <p><b>审计</b>{{ incident.current.auditNote }}</p>
          </section>
        </template>
      </DetailPageTemplate>

      <p v-if="actionNotice" class="op-notice">{{ actionNotice }}</p>

      <BaseDrawer v-model:open="mergeOpen" title="合并事件" :width="540">
        <div class="op-form">
          <p class="op-hint">
            把当前事件的全部发作并入目标事件，当前事件置为 MERGED；父子/合并关系与操作人写入审计。
          </p>
          <label class="op-field">
            <span>目标事件</span>
            <select v-model="mergeTargetId" class="op-select">
              <option value="">选择目标事件</option>
              <option v-for="t in mergeTargets" :key="t.publicId" :value="t.bizNo">
                {{ t.bizNo }} · {{ t.title }}（{{ labelOf(INCIDENT_STATUS_LABELS, t.status) }}）
              </option>
            </select>
          </label>
          <BaseInput v-model="mergeReason" label="合并原因（必填）" placeholder="同一故障重复建单" />
          <p v-if="actionError" class="op-error">{{ actionError }}</p>
        </div>
        <template #footer>
          <BaseButton @click="mergeOpen = false">取消</BaseButton>
          <BaseButton type="primary" :loading="acting" @click="submitMerge">确认合并</BaseButton>
        </template>
      </BaseDrawer>

      <BaseDrawer v-model:open="splitOpen" title="拆分发作" :width="580">
        <div class="op-form">
          <p class="op-hint">
            选中的发作会迁入新事件，原事件保留其余发作；不能拆分全部发作。
          </p>
          <div class="op-list">
            <label v-for="ep in splitCandidates" :key="ep.incidentAlertId" class="op-check">
              <input
                type="checkbox"
                :checked="splitSelected.includes(ep.incidentAlertId)"
                @change="toggleSplit(ep.incidentAlertId)"
              />
              <span class="mono">{{ ep.publicId ?? ep.episodeNo ?? `#${ep.incidentAlertId}` }}</span>
              <span class="op-meta">
                {{ ep.alertType ?? '—' }} · {{ labelOf(INCIDENT_EPISODE_STATUS_LABELS, ep.status) }} ·
                {{ (ep.firstTriggeredAt ?? ep.startedAt ?? '').replace('T', ' ').slice(0, 19) || '—' }}
              </span>
            </label>
          </div>
          <BaseInput v-model="splitReason" label="拆分原因（必填）" placeholder="误归并，需独立处理" />
          <p v-if="actionError" class="op-error">{{ actionError }}</p>
        </div>
        <template #footer>
          <BaseButton @click="splitOpen = false">取消</BaseButton>
          <BaseButton type="primary" :loading="acting" @click="submitSplit">确认拆分</BaseButton>
        </template>
      </BaseDrawer>

      <ReviewDrawer v-model:open="reviewOpen" :incident-id="detailId" />
  </div>
</template>

<style scoped>
.detail-page-wrap {
  flex: 1;
  min-width: 0;
  overflow-y: auto;
  background: transparent;
}
h2.sec {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line);
  font-size: 13px;
  font-weight: 680;
  color: var(--txt);
}
h2.sec .n {
  color: var(--txt-3);
  font-weight: 400;
  font-size: 10px;
  margin-left: auto;
  font-family: var(--font-mono);
}
.impact-line {
  font-size: 11px;
  color: var(--txt-2);
}
.below-sec {
  padding: 16px 18px;
  border-radius: 15px;
  border: 1px solid var(--line-strong);
  background: var(--surface);
  box-shadow: var(--edge), var(--e1);
}
.below-sec :deep(.topo-wrap) {
  max-width: 720px;
}
.review {
  font-size: 11.5px;
  color: var(--txt-2);
  line-height: 1.8;
}
.review b {
  color: var(--txt-2);
  font-weight: 600;
  margin-right: 6px;
}
.review p {
  margin-bottom: 4px;
}
.op-notice {
  margin: 0 0 16px;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px solid rgba(122, 205, 176, 0.26);
  background: rgba(122, 205, 176, 0.08);
  color: #a4e0cb;
  font-size: 11.5px;
}
.op-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.op-hint {
  font-size: 12px;
  color: var(--txt-3);
  line-height: 1.7;
  margin: 0;
}
.op-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: var(--txt-2);
}
.op-select {
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--surface, #fff);
  color: var(--txt-1);
  font-size: 13px;
}
.op-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 260px;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 6px;
}
.op-check {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
}
.op-check:hover {
  background: var(--bg-2, #f5f7fa);
}
.op-check .mono {
  font-family: var(--mono, monospace);
  color: var(--txt-1);
}
.op-meta {
  color: var(--txt-3);
  margin-left: auto;
}
.op-error {
  font-size: 12px;
  color: var(--danger, #c0392b);
  margin: 0;
}
</style>
