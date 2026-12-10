<script setup lang="ts">
/* 事件详情（M4-54 交互重构 / M4-55 工单下线）
 * 目标：普通用户打开后先看到「现在到哪一步、下一步点什么」，再按需看时间线/证据/处置记录。
 * 契约：GET /incidents/{ref} 返回 incident_id / public_id / biz_no / status / revision /
 * review_status / business / environment / episodes / reviews / dispositions；
 * 无 severity/asset 字段。工单已下线，处置记录取最近一次分析的规则动作执行结果。
 * 操作：复核（POST /reviews）、合并 / 拆分收进「更多操作」，只在状态允许时出现。 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppIcon from '@/components/icons/AppIcon.vue'
import DetailPageTemplate from '@/views/templates/DetailPageTemplate.vue'
import Timeline from '@/components/detail/Timeline.vue'
import RcaPanel from '@/components/detail/RcaPanel.vue'
import TopologySvg from '@/components/detail/TopologySvg.vue'
import EpisodeTable from '@/components/detail/EpisodeTable.vue'
import ReviewDrawer from '@/components/detail/ReviewDrawer.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import MoreActions from '@/components/ui/MoreActions.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import {
  INCIDENT_EPISODE_STATUS_LABELS,
  INCIDENT_STATUS_LABELS,
  REVIEW_STATUS_LABELS,
  SEVERITY_LABELS,
  labelOf,
} from '@/utils/labels'
import { ApiClientError } from '@/api/client'
import { fetchIncidentRows, mergeIncident, splitIncident } from '@/api/endpoints'
import { useIncidentStore } from '@/stores/incident'
import type { IncidentListRowDto } from '@/api/types'

const route = useRoute()
const router = useRouter()
const incident = useIncidentStore()

const reviewOpen = ref(false)
const detailId = computed(() => String(route.params.id))

function statusTone(s: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (['CLOSED', 'RECOVERED'].includes(s)) return 'ok'
  if (['ACTIVE', 'RECOVERING'].includes(s)) return 'warning'
  return 'neutral'
}

function fmtTime(ts?: string | null): string {
  if (!ts) return '—'
  return ts.replace('T', ' ').replace('Z', '').slice(0, 16)
}

const status = computed(() => incident.record?.status ?? '')
const reviewed = computed(() => incident.record?.reviewStatus === 'REVIEWED')
const canOperate = computed(() => !['CLOSED', 'MERGED'].includes(status.value))

/** 状态说明条：告诉用户现在是什么阶段、接下来该做什么 */
const stage = computed(() => {
  const map: Record<string, { label: string; tone: string; text: string; action: string }> = {
    ACTIVE: {
      label: '故障处理中',
      tone: 'warn',
      text: '事件仍在发生或刚触发。先看下面的「事件经过」和右侧「根因与证据」，确认影响范围。',
      action: '需要通知相关人时查看下方「处置记录」；恢复后点击「完成复核」。',
    },
    RECOVERING: {
      label: '回落确认中',
      tone: 'warn',
      text: '指标已经回落，系统正在确认这次恢复是否稳定，避免抖动被误判为已恢复。',
      action: '观察一段时间；确认稳定后点击「完成复核」，记录根因与处置结果。',
    },
    RECOVERED: reviewed.value
      ? {
          label: '已恢复 · 已复核',
          tone: 'ok',
          text: '指标已恢复，人工复核也已完成。系统会按关闭策略把事件置为已关闭。',
          action: '通常不需要再操作；如需补充说明，可以点「补充复核」。',
        }
      : {
          label: '已恢复 · 等待人工复核',
          tone: 'ok',
          text: '指标已恢复，但事件还没有关闭。系统要求至少一次人工复核，防止误关或漏掉根因。',
          action: '点击「完成复核」，填写实际根因、判断依据和处置结果。',
        },
    CLOSED: {
      label: '已关闭',
      tone: 'ok',
      text: '事件已关闭，页面上保留完整时间线和复核记录，仅供查阅。',
      action: '如果问题再次出现，系统会生成新的告警发作或新事件。',
    },
    MERGED: {
      label: '已合并到其他事件',
      tone: 'neutral',
      text: incident.record?.parentIncidentId
        ? `这条事件已并入 ${incident.record.parentIncidentId}，请到目标事件继续处理。`
        : '这条事件已并入其他事件，请到目标事件继续处理。',
      action: '当前事件不再单独推进，仅供追溯。',
    },
  }
  return map[status.value] ?? {
    label: labelOf(INCIDENT_STATUS_LABELS, status.value),
    tone: 'neutral',
    text: '正在读取事件状态。',
    action: '',
  }
})

const reviewButtonLabel = computed(() => (reviewed.value ? '补充复核' : '完成复核'))

async function load(): Promise<void> {
  await incident.load(detailId.value)
}

onMounted(() => {
  void load()
})

function goChat(): void {
  void router.push('/')
}

function openReview(): void {
  reviewOpen.value = true
}

/* ---------- 人工合并 / 拆分（M1-IN-05；收进「更多操作」） ---------- */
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
const canSplit = computed(() => canOperate.value && splitCandidates.value.length > 1)

function opError(e: unknown): string {
  if (e instanceof ApiClientError) {
    if (e.code === 'COMMON-1409') return '他人已更新，请刷新后重试'
    if (e.code === 'INC-1003') {
      const reason = (e.details as Record<string, unknown> | undefined)?.reason
      return `当前状态不允许这个操作：${String(reason ?? e.message)}`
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
    actionError.value = '请选择要合并到的目标事件'
    return
  }
  if (!mergeReason.value.trim()) {
    actionError.value = '请填写合并原因'
    return
  }
  if (expectedRevision.value < 1) {
    actionError.value = '缺少事件修订号，请关闭后刷新页面重试'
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
    actionNotice.value = '已合并到目标事件，当前事件进入「已合并」。'
    void load()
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
    actionError.value = '请选择要迁出的告警发作'
    return
  }
  if (splitSelected.value.length >= splitCandidates.value.length) {
    actionError.value = '不能拆分全部发作，至少要保留一条'
    return
  }
  if (!splitReason.value.trim()) {
    actionError.value = '请填写拆分原因'
    return
  }
  if (expectedRevision.value < 1) {
    actionError.value = '缺少事件修订号，请关闭后刷新页面重试'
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
    void load()
  } catch (e) {
    actionError.value = opError(e)
  } finally {
    acting.value = false
  }
}

/* 处置记录：取事件详情返回的 dispositions（最近一次分析的规则动作执行结果） */
const DISPOSITION_TYPE_TEXT: Record<string, string> = {
  notify: '发送通知', analysis_task: '生成分析任务', attach_evidence: '附加证据',
  create_ticket: '建单（历史）',
}
const DISPOSITION_STATUS_TEXT: Record<string, string> = {
  OK: '已完成', DISPATCHED: '已投递', QUEUED: '排队中', PENDING: '待执行',
  FAILED: '失败', SKIPPED: '已跳过', UNKNOWN: '未知',
}
function dispositionTone(s: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (['OK', 'DISPATCHED', 'QUEUED'].includes(s)) return 'ok'
  if (['PENDING'].includes(s)) return 'warning'
  if (['FAILED'].includes(s)) return 'critical'
  return 'neutral'
}
const dispositions = computed(() => incident.current?.dispositions ?? [])
</script>

<template>
  <div class="detail-page-wrap">
    <div v-if="incident.loading && !incident.current" class="loading-block">正在加载事件…</div>
    <ErrorState
      v-else-if="incident.error && !incident.current"
      :text="incident.error"
      @retry="load"
    />
    <DetailPageTemplate
      v-else-if="incident.current"
      kicker="事件详情 · INCIDENT"
      :title="incident.current.title"
      :meta="`${incident.record?.bizNo ?? incident.current.id}${incident.record?.business ? ` · 业务 ${incident.record?.business}` : ''} · 环境 ${incident.record?.environment || '—'} · 首次告警 ${fmtTime(incident.record?.firstAlertAt)}`"
    >
      <template #tags>
        <StatusTag :tone="statusTone(status)" :text="labelOf(INCIDENT_STATUS_LABELS, status)" />
        <StatusTag
          v-if="incident.record?.reviewStatus"
          :tone="reviewed ? 'ok' : 'warning'"
          :text="labelOf(REVIEW_STATUS_LABELS, incident.record.reviewStatus)"
        />
        <StatusTag
          v-if="incident.record?.severity"
          :tone="['CRITICAL', 'HIGH'].includes(incident.record.severity) ? 'critical' : 'neutral'"
          :text="labelOf(SEVERITY_LABELS, incident.record.severity)"
        />
        <span v-if="incident.record?.recoveredAt" class="impact-line">
          恢复于 {{ fmtTime(incident.record.recoveredAt) }}
        </span>
      </template>

      <template #actions>
        <BaseButton v-if="canOperate" type="primary" @click="openReview">
          <AppIcon name="check" :size="13" />{{ reviewButtonLabel }}
        </BaseButton>
        <BaseButton @click="goChat"><AppIcon name="chat" :size="13" />转入对话</BaseButton>
        <MoreActions
          v-if="canOperate || canSplit"
          :actions="[
            { label: '合并到其他事件', hidden: !canOperate, onClick: openMerge },
            { label: '拆分告警发作', hidden: !canSplit, onClick: openSplit },
          ]"
        />
      </template>

      <template #notice>
        <div class="stage-bar" :class="`is-${stage.tone}`">
          <div class="stage-row">
            <span class="stage-label"><i />{{ stage.label }}</span>
            <span class="stage-hint">{{ stage.text }}</span>
          </div>
          <p v-if="stage.action" class="stage-next"><b>下一步</b>{{ stage.action }}</p>
        </div>
        <p v-if="actionNotice" class="op-notice">{{ actionNotice }}</p>
      </template>

      <template #left>
        <h2 class="sec">事件经过<span class="n">告警触发 → 恢复 → 人工复核</span></h2>
        <Timeline v-if="incident.current.timeline.length" :entries="incident.current.timeline" />
        <div v-else class="empty-block">还没有时间线记录。</div>
      </template>

      <template #right>
        <h2 class="sec">根因与证据<span class="n">没有分析结果时可直接人工复核</span></h2>
        <RcaPanel :rca="incident.current.rca" @review="openReview" />
      </template>

      <template #below>
        <section v-if="incident.current.topology.nodes.length > 0" class="below-sec">
          <h2 class="sec">依赖拓扑<span class="n">节点状态标注影响范围</span></h2>
          <TopologySvg :topo="incident.current.topology" />
        </section>

        <section class="below-sec">
          <h2 class="sec">
            处置记录
            <span class="n">{{ dispositions.length }} 条 · 命中的规则动作与执行结果</span>
          </h2>
          <p class="sec-hint">
            规则命中后会自动执行「发送通知 / 生成分析任务 / 附加证据」等动作，
            这里显示最近一次分析实际执行了哪些动作以及是否成功。工单能力已下线。
          </p>
          <div v-if="dispositions.length" class="disp-list">
            <div v-for="(d, idx) in dispositions" :key="`${d.type}-${idx}`" class="disp-row">
              <div class="disp-main">
                <span class="disp-type">{{ DISPOSITION_TYPE_TEXT[d.type] ?? d.type }}</span>
                <span v-if="d.ruleCode" class="disp-rule">规则 {{ d.ruleCode }}</span>
                <StatusTag
                  :tone="dispositionTone(d.status)"
                  :text="DISPOSITION_STATUS_TEXT[d.status] ?? d.status"
                />
              </div>
              <p v-if="d.conclusion" class="disp-note">{{ d.conclusion }}</p>
              <p v-if="d.reason" class="disp-note is-reason">{{ d.reason }}</p>
            </div>
          </div>
          <div v-else class="empty-block">还没有处置记录，说明最近一次分析没有命中带动作的规则。</div>
        </section>

        <section v-if="incident.current.episodes.length > 0" class="below-sec">
          <h2 class="sec">告警发作<span class="n">同一次事件里的多次触发</span></h2>
          <EpisodeTable :rows="incident.current.episodes" />
        </section>

        <section class="below-sec review">
          <h2 class="sec">复核记录</h2>
          <p>{{ incident.current.reviewNote }}</p>
          <p class="audit">所有状态变更、合并/拆分和处置动作都会记录操作人与时间戳。</p>
        </section>
      </template>
    </DetailPageTemplate>

    <BaseDrawer v-model:open="mergeOpen" title="合并到其他事件" :width="540">
      <div class="op-form">
        <p class="op-hint">
          把当前事件的全部告警发作并入目标事件，当前事件标记为「已合并」。
          合并后请在目标事件继续处理，原事件只保留追溯信息。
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
        <BaseInput v-model="mergeReason" label="合并原因（必填）" placeholder="同一故障被重复建成了两条事件" />
        <p v-if="actionError" class="op-error">{{ actionError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="mergeOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="acting" @click="submitMerge">确认合并</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="splitOpen" title="拆分告警发作" :width="580">
      <div class="op-form">
        <p class="op-hint">
          选中的告警发作会迁入一条新事件，原事件保留其余发作。
          至少要保留一条，不能把所有发作都拆出去。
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
              {{ fmtTime(ep.firstTriggeredAt ?? ep.startedAt) }}
            </span>
          </label>
        </div>
        <BaseInput v-model="splitReason" label="拆分原因（必填）" placeholder="误归并，需要独立处理" />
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
.loading-block {
  padding: 28px 4px;
  color: var(--txt-3);
  font-size: 12px;
}
.stage-bar {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 14px 0 2px;
  padding: 11px 14px;
  border: 1px solid var(--glass-line-soft);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.025);
}
.stage-bar.is-warn {
  border-color: rgba(226, 163, 54, 0.24);
  background: rgba(226, 163, 54, 0.05);
}
.stage-bar.is-ok {
  border-color: rgba(122, 205, 176, 0.22);
  background: rgba(122, 205, 176, 0.045);
}
.stage-row {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
}
.stage-label {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  flex: none;
  color: var(--txt);
  font-size: 12.5px;
  font-weight: 600;
}
.stage-label i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--txt-3);
}
.stage-bar.is-warn .stage-label i {
  background: var(--warn);
}
.stage-bar.is-ok .stage-label i {
  background: var(--ok);
}
.stage-hint {
  color: var(--txt-2);
  font-size: 11.5px;
  line-height: 1.65;
}
.stage-next {
  margin: 0;
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.6;
}
.stage-next b {
  margin-right: 7px;
  color: var(--txt-2);
  font-weight: 600;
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
.sec-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.sec-head h2.sec {
  flex: 1;
}
.sec-hint {
  margin: -4px 0 10px;
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.65;
}
.impact-line {
  font-size: 11px;
  color: var(--txt-2);
}
.disp-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.disp-row {
  padding: 10px 12px;
  border: 1px solid var(--glass-line-soft);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.02);
}
.disp-main {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.disp-type {
  color: var(--txt);
  font-size: 12.5px;
  font-weight: 600;
}
.disp-rule {
  color: var(--txt-3);
  font-size: 11px;
  font-family: var(--font-mono);
}
.disp-note {
  margin: 6px 0 0;
  color: var(--txt-2);
  font-size: 11.5px;
  line-height: 1.6;
}
.disp-note.is-reason {
  color: var(--sev);
}
.below-sec {
  padding: 16px 0;
  border-top: 1px solid var(--border-subtle);
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}
.below-sec :deep(.topo-wrap) {
  max-width: 720px;
}
.review {
  font-size: 11.5px;
  color: var(--txt-2);
  line-height: 1.8;
}
.review p {
  margin-bottom: 4px;
}
.review .audit {
  color: var(--txt-3);
}
.empty-block {
  padding: 14px;
  border: 1px dashed var(--line);
  border-radius: 10px;
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.65;
}
.op-notice {
  margin: 10px 0 0;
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
  background: var(--panel-2);
  color: var(--txt);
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
  background: rgba(255, 255, 255, 0.045);
}
.op-check .mono {
  font-family: var(--font-mono);
  color: var(--txt);
}
.op-meta {
  color: var(--txt-3);
  margin-left: auto;
}
.op-error {
  font-size: 12px;
  color: var(--sev);
  margin: 0;
}
</style>
