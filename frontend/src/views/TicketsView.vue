<script setup lang="ts">
/* M1-FE-03 · 工单页：列表 + 详情抽屉 + 状态操作（POST /tickets/{id}/status）+ 追加（POST /tickets/{id}/append）
 * 冲突 COMMON-1409 → ErrorState「他人已更新，请刷新后重试」 */
import { computed, onMounted, reactive, ref } from 'vue'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { ApiClientError } from '@/api/client'
import {
  closeTicket,
  createTicketTarget,
  fetchCredentials,
  fetchTicketTargets,
  updateTicketTarget,
} from '@/api/endpoints'
import type { CredentialDto, TicketDto, TicketTargetDto } from '@/api/types'
import { useTicketStore } from '@/stores/ticket'
import { SEVERITY_LABELS, labelOf } from '@/utils/labels'

const store = useTicketStore()

const incidentFilter = ref('')
const statusFilter = ref('')
const page = ref(1)
const pageSize = 20

const filteredRows = computed(() =>
  store.tickets.filter((t) => {
    if (statusFilter.value && t.status !== statusFilter.value) return false
    const kw = incidentFilter.value.trim()
    if (!kw) return true
    return [t.publicId, t.bizNo, t.targetCode, t.title, String(t.incidentId ?? '')]
      .some((v) => String(v ?? '').toLowerCase().includes(kw.toLowerCase()))
  }),
)

const selected = ref<TicketDto | null>(null)
const drawerOpen = ref(false)
const toStatus = ref('')
const appendContent = ref('')
const acting = ref(false)
const actionError = ref('')
const conflict = ref(false)

const STATUS_TEXT: Record<string, string> = {
  CREATED: '已创建',
  PENDING_ASSIGN: '待派单',
  PROCESSING: '处理中',
  RESOLVED: '已解决',
  CLOSED: '已关闭',
  CANCELED: '已取消',
}
const RECONCILE_TEXT: Record<string, string> = {
  NA: '—',
  PENDING: '待对账',
  MATCHED: '已对账',
  MISMATCH: '不一致',
}

/** 与后端 modules/ticket/service.py::TRANSITIONS 保持一致（04 §9 状态机） */
const TRANSITIONS: Record<string, string[]> = {
  CREATED: ['PENDING_ASSIGN', 'PROCESSING', 'CANCELED'],
  PENDING_ASSIGN: ['PROCESSING', 'CANCELED'],
  PROCESSING: ['RESOLVED', 'CANCELED'],
  RESOLVED: ['CLOSED', 'CANCELED'],
  CLOSED: ['PROCESSING'],
  CANCELED: [],
}
const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'CREATED', label: '已创建' },
  { value: 'PENDING_ASSIGN', label: '待派单' },
  { value: 'PROCESSING', label: '处理中' },
  { value: 'RESOLVED', label: '已解决' },
  { value: 'CLOSED', label: '已关闭' },
  { value: 'CANCELED', label: '已取消' },
]

function statusTone(s: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (['CLOSED', 'RESOLVED', 'MATCHED'].includes(s)) return 'ok'
  if (['PROCESSING', 'PENDING_ASSIGN', 'CREATED'].includes(s)) return 'warning'
  if (['CANCELED', 'MISMATCH'].includes(s)) return 'critical'
  return 'neutral'
}

function channelText(c?: string | null): string {
  return c === 'HTTP' ? 'HTTP 外部' : c === 'BUILTIN' ? '内置' : (c ?? '—')
}

/** 列表加载：分页参数由后端控制，过滤在前端完成（后端 incident_id 仅接受数字） */
function load(): void {
  void store.load()
}
onMounted(load)

function openDrawer(row: unknown): void {
  selected.value = row as TicketDto
  toStatus.value = ''
  appendContent.value = ''
  actionError.value = ''
  conflict.value = false
  drawerOpen.value = true
  void store.refreshOne(selected.value.publicId).then(() => {
    const fresh = store.tickets.find((t) => t.publicId === selected.value?.publicId)
    if (fresh && selected.value) selected.value = { ...selected.value, ...fresh }
  }).catch(() => { /* 详情拉取失败时保留列表行 */ })
}

const ticketRef = (t: TicketDto | null): string => (t ? t.publicId || String(t.workOrderId) : '')

/** 冲突后：重新拉取单条，刷新 revision */
async function reloadAfterConflict(): Promise<void> {
  if (!selected.value) return
  acting.value = true
  try {
    await store.refreshOne(ticketRef(selected.value))
    const fresh = store.tickets.find((t) => t.publicId === ticketRef(selected.value))
    if (fresh) selected.value = { ...selected.value, ...fresh }
    conflict.value = false
  } finally {
    acting.value = false
  }
}

async function submitStatus(): Promise<void> {
  if (!selected.value || !toStatus.value) return
  acting.value = true
  actionError.value = ''
  conflict.value = false
  try {
    await store.changeStatus(ticketRef(selected.value), {
      to: toStatus.value,
      expectedRevision: selected.value.revision,
    })
    await store.refreshOne(ticketRef(selected.value))
    const fresh = store.tickets.find((t) => t.publicId === ticketRef(selected.value))
    if (fresh) selected.value = { ...selected.value, ...fresh }
    toStatus.value = ''
  } catch (e) {
    if (e instanceof ApiClientError && e.code === 'COMMON-1409') conflict.value = true
    else actionError.value = e instanceof Error ? e.message : '状态变更失败'
  } finally {
    acting.value = false
  }
}

/** 关单：RESOLVED → CLOSED（独立入口，同事务写 CLOSE outbox） */
async function submitClose(): Promise<void> {
  if (!selected.value) return
  acting.value = true
  actionError.value = ''
  conflict.value = false
  try {
    await closeTicket(ticketRef(selected.value), selected.value.revision)
    await store.refreshOne(ticketRef(selected.value))
    const fresh = store.tickets.find((t) => t.publicId === ticketRef(selected.value))
    if (fresh) selected.value = { ...selected.value, ...fresh }
  } catch (e) {
    if (e instanceof ApiClientError && e.code === 'COMMON-1409') conflict.value = true
    else actionError.value = e instanceof Error ? e.message : '关单失败'
  } finally {
    acting.value = false
  }
}

async function submitAppend(): Promise<void> {
  if (!selected.value || !appendContent.value) return
  acting.value = true
  actionError.value = ''
  conflict.value = false
  try {
    await store.append(ticketRef(selected.value), {
      content: appendContent.value,
      expectedRevision: selected.value.revision,
    })
    await store.refreshOne(ticketRef(selected.value))
    const fresh = store.tickets.find((t) => t.publicId === ticketRef(selected.value))
    if (fresh) selected.value = { ...selected.value, ...fresh }
    appendContent.value = ''
  } catch (e) {
    if (e instanceof ApiClientError && e.code === 'COMMON-1409') conflict.value = true
    else actionError.value = e instanceof Error ? e.message : '追加失败'
  } finally {
    acting.value = false
  }
}

/* ---------- 工单目标（M4-06 外部 HTTP 通道） ---------- */
type MapRow = { key: string; value: string }
const SEVERITIES = ['HIGH', 'MEDIUM', 'LOW'] as const

const targetsOpen = ref(false)
const targets = ref<TicketTargetDto[]>([])
const targetLoading = ref(false)
const targetError = ref('')
const targetNotice = ref('')

const targetEditOpen = ref(false)
const editingTarget = ref<TicketTargetDto | null>(null)
const targetSaving = ref(false)
const targetFormError = ref('')

const targetForm = reactive({
  targetCode: '',
  name: '',
  channel: 'BUILTIN' as 'BUILTIN' | 'HTTP',
  endpoint: '',
  idempotencyHeader: '',
  timeoutS: '10',
  credentialRef: '',
  authHeader: 'Authorization',
  authScheme: 'Bearer',
  queue: '',
  dutyGroup: '',
  autoResolve: false,
  resolvedStatus: '',
  severityMap: [] as MapRow[],
  queueMap: [] as MapRow[],
  dutyMap: [] as MapRow[],
})

function rowsToMap(rows: MapRow[]): Record<string, string> {
  const out: Record<string, string> = {}
  for (const row of rows) {
    const key = row.key.trim()
    const value = row.value.trim()
    if (key && value) out[key] = value
  }
  return out
}

function mapToRows(value: unknown): MapRow[] {
  if (!value || typeof value !== 'object') return []
  return Object.entries(value as Record<string, unknown>).map(([k, v]) => ({
    key: k, value: String(v ?? ''),
  }))
}

async function loadTargets(): Promise<void> {
  targetLoading.value = true
  targetError.value = ''
  try {
    targets.value = await fetchTicketTargets()
  } catch (e) {
    targetError.value = e instanceof Error ? e.message : '工单目标加载失败'
  } finally {
    targetLoading.value = false
  }
}

async function openTargets(): Promise<void> {
  targetNotice.value = ''
  targetError.value = ''
  targetsOpen.value = true
  await Promise.all([loadTargets(), loadCredOptions()])
}

/* 凭据下拉：只列元信息，选中后写入 credential_ref（引用键） */
const credOptions = ref<CredentialDto[]>([])

async function loadCredOptions(): Promise<void> {
  try {
    const res = await fetchCredentials({ page: 1, pageSize: 100 })
    credOptions.value = res.items
  } catch {
    credOptions.value = []
  }
}

function resetTargetForm(): void {
  targetForm.targetCode = ''
  targetForm.name = ''
  targetForm.channel = 'BUILTIN'
  targetForm.endpoint = ''
  targetForm.idempotencyHeader = ''
  targetForm.timeoutS = '10'
  targetForm.credentialRef = ''
  targetForm.authHeader = 'Authorization'
  targetForm.authScheme = 'Bearer'
  targetForm.queue = ''
  targetForm.dutyGroup = ''
  targetForm.autoResolve = false
  targetForm.resolvedStatus = ''
  targetForm.severityMap = []
  targetForm.queueMap = []
  targetForm.dutyMap = []
  targetFormError.value = ''
}

function openTargetCreate(): void {
  editingTarget.value = null
  resetTargetForm()
  targetEditOpen.value = true
}

function openTargetEdit(row: TicketTargetDto): void {
  editingTarget.value = row
  /* 响应经 client 反序列化为 camelCase；兼容后端原始 snake_case，避免编辑丢字段 */
  const p = (row.params ?? {}) as Record<string, unknown>
  const pick = (snake: string, camel: string): unknown =>
    p[snake] !== undefined ? p[snake] : p[camel]
  targetForm.targetCode = row.targetCode
  targetForm.name = row.name
  targetForm.channel = row.channel
  targetForm.endpoint = String(pick('endpoint', 'endpoint') ?? '')
  targetForm.idempotencyHeader = String(pick('idempotency_header', 'idempotencyHeader') ?? '')
  targetForm.timeoutS = String(pick('timeout_s', 'timeoutS') ?? '10')
  targetForm.credentialRef = String(pick('credential_ref', 'credentialRef') ?? '')
  targetForm.authHeader = String(pick('auth_header', 'authHeader') ?? 'Authorization')
  targetForm.authScheme = String(pick('auth_scheme', 'authScheme') ?? 'Bearer')
  targetForm.queue = String(pick('queue', 'queue') ?? '')
  targetForm.dutyGroup = String(pick('duty_group', 'dutyGroup') ?? '')
  targetForm.autoResolve = Boolean(pick('auto_resolve_on_external', 'autoResolveOnExternal'))
  targetForm.resolvedStatus = String(pick('resolved_external_status', 'resolvedExternalStatus') ?? '')
  targetForm.severityMap = mapToRows(pick('severity_mapping', 'severityMapping'))
  targetForm.queueMap = mapToRows(pick('queue_mapping', 'queueMapping'))
  targetForm.dutyMap = mapToRows(pick('duty_group_mapping', 'dutyGroupMapping'))
  targetFormError.value = ''
  targetEditOpen.value = true
}

function buildTargetParams(): Record<string, unknown> {
  const params: Record<string, unknown> = {}
  if (targetForm.channel === 'HTTP') {
    params.endpoint = targetForm.endpoint.trim()
    if (targetForm.idempotencyHeader.trim()) params.idempotency_header = targetForm.idempotencyHeader.trim()
    const timeout = Number(targetForm.timeoutS)
    if (Number.isFinite(timeout) && timeout > 0) params.timeout_s = timeout
    if (targetForm.credentialRef.trim()) params.credential_ref = targetForm.credentialRef.trim()
    if (targetForm.authHeader.trim()) params.auth_header = targetForm.authHeader.trim()
    if (targetForm.authScheme.trim()) params.auth_scheme = targetForm.authScheme.trim()
    if (targetForm.queue.trim()) params.queue = targetForm.queue.trim()
    if (targetForm.dutyGroup.trim()) params.duty_group = targetForm.dutyGroup.trim()
    if (targetForm.autoResolve) params.auto_resolve_on_external = true
    if (targetForm.resolvedStatus.trim()) params.resolved_external_status = targetForm.resolvedStatus.trim()
  }
  const severity = rowsToMap(targetForm.severityMap)
  const queueMap = rowsToMap(targetForm.queueMap)
  const dutyMap = rowsToMap(targetForm.dutyMap)
  if (Object.keys(severity).length > 0) params.severity_mapping = severity
  if (Object.keys(queueMap).length > 0) params.queue_mapping = queueMap
  if (Object.keys(dutyMap).length > 0) params.duty_group_mapping = dutyMap
  return params
}

function validateTarget(): string {
  if (!targetForm.name.trim()) return '请填写目标名称'
  if (!editingTarget.value && !targetForm.targetCode.trim()) return '请填写目标编码'
  if (targetForm.channel === 'HTTP' && !targetForm.endpoint.trim()) return 'HTTP 通道必须填写接入地址'
  const timeout = Number(targetForm.timeoutS)
  if (targetForm.channel === 'HTTP' && (!Number.isFinite(timeout) || timeout <= 0)) return '超时需为正数秒'
  return ''
}

async function saveTarget(): Promise<void> {
  targetFormError.value = validateTarget()
  if (targetFormError.value) return
  targetSaving.value = true
  try {
    const params = buildTargetParams()
    if (editingTarget.value) {
      await updateTicketTarget(editingTarget.value.targetId, {
        name: targetForm.name.trim(),
        params,
        expectedRevision: editingTarget.value.revision,
      })
      targetNotice.value = `已更新目标「${targetForm.name.trim()}」`
    } else {
      await createTicketTarget({
        targetCode: targetForm.targetCode.trim(),
        name: targetForm.name.trim(),
        channel: targetForm.channel,
        params,
      })
      targetNotice.value = `已创建目标「${targetForm.name.trim()}」`
    }
    targetEditOpen.value = false
    await loadTargets()
  } catch (e) {
    const msg = e instanceof Error ? e.message : '保存失败'
    targetFormError.value = /409/.test(msg) || /revision/i.test(msg)
      ? '目标已被他人修改，请关闭后刷新再试'
      : msg
  } finally {
    targetSaving.value = false
  }
}

async function toggleTarget(row: TicketTargetDto): Promise<void> {
  targetError.value = ''
  try {
    await updateTicketTarget(row.targetId, {
      enabled: !row.enabled,
      expectedRevision: row.revision,
    })
    targetNotice.value = `${row.enabled ? '已停用' : '已启用'}目标「${row.name}」`
    await loadTargets()
  } catch (e) {
    targetError.value = e instanceof Error ? e.message : '状态更新失败'
  }
}

function addMapping(which: 'severityMap' | 'queueMap' | 'dutyMap'): void {
  targetForm[which].push({ key: '', value: '' })
}

function removeMapping(which: 'severityMap' | 'queueMap' | 'dutyMap', index: number): void {
  targetForm[which].splice(index, 1)
}

const targetColumns: TableColumn[] = [
  { key: 'targetCode', title: '编码', width: '150px', mono: true },
  { key: 'name', title: '名称' },
  { key: 'channel', title: '通道', width: '90px' },
  { key: 'endpoint', title: '接入地址' },
  { key: 'enabled', title: '状态', width: '90px' },
  { key: 'revision', title: '修订', width: '70px' },
  { key: 'actions', title: '操作', width: '150px' },
]

const columns: TableColumn[] = [
  { key: 'publicId', title: '单号', width: '200px', mono: true },
  { key: 'targetCode', title: '目标', width: '130px' },
  { key: 'channel', title: '通道', width: '100px' },
  { key: 'title', title: '标题' },
  { key: 'severity', title: '严重级', width: '90px' },
  { key: 'status', title: '状态', width: '110px' },
  { key: 'revision', title: '修订', width: '70px' },
  { key: 'createdAt', title: '创建时间', width: '170px', mono: true },
]
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="工单列表"
    :total="store.total"
    :page-size="pageSize"
    :loading="store.loading"
    @update:page="load"
  >
    <template #actions>
      <BaseButton @click="openTargets">工单目标</BaseButton>
    </template>
    <template #filters>
      <BaseInput
        v-model="incidentFilter"
        placeholder="按单号 / 标题 / 事件 ID 过滤"
        style="width: 240px"
      />
      <select v-model="statusFilter" class="filter-select" aria-label="状态筛选">
        <option v-for="o in STATUS_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
      </select>
      <BaseButton @click="load">刷新</BaseButton>
    </template>

    <ErrorState v-if="store.error" :text="store.error" @retry="load" />
    <BaseTable
      v-else
      :columns="columns"
      :rows="filteredRows"
      row-key="publicId"
      :loading="store.loading"
      class="clickable"
      @row-click="openDrawer"
    >
      <template #cell-channel="{ value }">{{ value ? channelText(String(value)) : '—' }}</template>
      <template #cell-status="{ value }">
        <StatusTag :tone="statusTone(String(value))" :text="STATUS_TEXT[String(value)] ?? String(value)" />
      </template>
      <template #empty>
        <EmptyState text="无匹配工单" hint="调整过滤条件后重试" />
      </template>
    </BaseTable>

    <BaseDrawer v-model:open="drawerOpen" :title="`工单详情 · ${selected?.publicId ?? ''}`" :width="460">
      <template v-if="conflict">
        <ErrorState
          text="他人已更新，请刷新后重试"
          detail="操作遇到修订冲突（COMMON-1409），重新加载后将获取最新修订号"
          :retrying="acting"
          retry-text="重新加载"
          @retry="reloadAfterConflict"
        />
      </template>
      <div v-else-if="selected" class="t-detail">
        <div class="t-grid">
          <div class="t-item"><b>单号</b><span class="mono">{{ selected.publicId }}</span></div>
          <div class="t-item"><b>业务号</b><span class="mono">{{ selected.bizNo ?? '—' }}</span></div>
          <div class="t-item"><b>目标 / 通道</b>{{ selected.targetCode ?? '—' }} · {{ channelText(selected.channel) }}</div>
          <div class="t-item"><b>状态</b><StatusTag :tone="statusTone(selected.status)" :text="STATUS_TEXT[selected.status] ?? selected.status" /></div>
          <div class="t-item"><b>严重级</b>{{ labelOf(SEVERITY_LABELS, selected.severity) }}</div>
          <div class="t-item"><b>关联事件</b><span class="mono">{{ selected.incidentId ?? '—' }}</span></div>
          <div class="t-item"><b>修订号</b><span class="mono">rev {{ selected.revision }}</span></div>
          <div class="t-item"><b>外部单</b><span class="mono">{{ selected.externalNo ?? '—' }}</span></div>
        </div>
        <p class="t-note">{{ selected.title ?? '—' }}</p>

        <div class="t-sec">状态变更</div>
        <div class="t-row">
          <select v-model="toStatus" class="filter-select">
            <option value="">选择目标状态</option>
            <option v-for="s in TRANSITIONS[selected.status] ?? []" :key="s" :value="s">
              {{ STATUS_TEXT[s] ?? s }}
            </option>
          </select>
          <BaseButton type="primary" :loading="acting" :disabled="!toStatus" @click="submitStatus">提交变更</BaseButton>
          <BaseButton v-if="selected.status === 'RESOLVED'" :loading="acting" @click="submitClose">
            关单
          </BaseButton>
        </div>

        <template v-if="selected.updates?.length">
          <div class="t-sec">操作流水</div>
          <ul class="t-flow">
            <li v-for="u in selected.updates" :key="u.updateId">
              <span class="mono">{{ u.createdAt ?? '—' }}</span>
              <b>{{ u.operation }}</b>
              <span class="mono">{{ u.operationKey ?? '' }}</span>
            </li>
          </ul>
        </template>

        <div class="t-sec">追加记录</div>
        <textarea v-model="appendContent" class="t-append" rows="3" placeholder="追加处理记录，将回填至工单" />
        <BaseButton type="primary" :loading="acting" :disabled="!appendContent" @click="submitAppend">提交追加</BaseButton>

        <p v-if="actionError" class="t-error">{{ actionError }}</p>
      </div>
    </BaseDrawer>

    <!-- 工单目标（M4-06）：内置 / HTTP 外部系统 -->
    <BaseDrawer v-model:open="targetsOpen" title="工单目标（外部系统）" :width="760">
      <div class="t-target">
        <div class="t-target-head">
          <p class="t-hint">内置工单无需登记；HTTP 目标会把工单投递到外部接口，并回写外部单号与状态。</p>
          <BaseButton type="primary" @click="openTargetCreate">新建目标</BaseButton>
        </div>
        <p v-if="targetNotice" class="t-ok">{{ targetNotice }}</p>
        <ErrorState v-if="targetError" :text="targetError" @retry="loadTargets" />
        <BaseTable v-else :columns="targetColumns" :rows="targets" row-key="targetId" :loading="targetLoading">
          <template #cell-channel="{ value }">{{ value === 'HTTP' ? 'HTTP 接口' : '内置' }}</template>
          <template #cell-endpoint="{ row }">
            <span class="mono">{{ (row as TicketTargetDto).params?.endpoint ?? '—' }}</span>
          </template>
          <template #cell-enabled="{ row }">
            <StatusTag
              :tone="(row as TicketTargetDto).enabled ? 'ok' : 'neutral'"
              :text="(row as TicketTargetDto).enabled ? '启用' : '停用'"
            />
          </template>
          <template #cell-actions="{ row }">
            <div class="t-row">
              <BaseButton @click.stop="openTargetEdit(row as TicketTargetDto)">编辑</BaseButton>
              <BaseButton @click.stop="toggleTarget(row as TicketTargetDto)">
                {{ (row as TicketTargetDto).enabled ? '停用' : '启用' }}
              </BaseButton>
            </div>
          </template>
          <template #empty>
            <EmptyState text="暂无工单目标" hint="外部系统请新建 HTTP 目标；内置工单直接使用平台通道" />
          </template>
        </BaseTable>
      </div>
    </BaseDrawer>

    <BaseDrawer
      v-model:open="targetEditOpen"
      :title="editingTarget ? `编辑工单目标 · ${editingTarget.name}` : '新建工单目标'"
      :width="760"
    >
      <div class="t-detail">
        <div class="t-grid">
          <BaseInput v-model="targetForm.targetCode" label="目标编码" :disabled="!!editingTarget" placeholder="itsm-prod" />
          <BaseInput v-model="targetForm.name" label="目标名称" placeholder="生产 ITSM" />
        </div>
        <label class="t-field">
          <span>通道</span>
          <select v-model="targetForm.channel" class="filter-select" :disabled="!!editingTarget">
            <option value="BUILTIN">内置工单（平台自建）</option>
            <option value="HTTP">HTTP 外部接口</option>
          </select>
        </label>

        <template v-if="targetForm.channel === 'HTTP'">
          <BaseInput v-model="targetForm.endpoint" label="接入地址（POST）" placeholder="https://tickets.example.com/api" />
          <p class="t-hint">
            私网/回环地址需在服务端 `OPS_EGRESS_PRIVATE_ALLOW` 显式放行；保存时会做出站预检。
          </p>
          <div class="t-grid">
            <BaseInput v-model="targetForm.idempotencyHeader" label="幂等头（可选）" placeholder="X-Idempotency-Key" />
            <BaseInput v-model="targetForm.timeoutS" label="超时（秒）" placeholder="10" />
          </div>
          <div class="t-grid">
            <BaseInput v-model="targetForm.authHeader" label="认证头（可选）" placeholder="Authorization" />
            <BaseInput v-model="targetForm.authScheme" label="认证方案（可选）" placeholder="Bearer" />
          </div>
          <label class="t-field">
            <span>凭据（可选）</span>
            <select v-model="targetForm.credentialRef" class="filter-select">
              <option value="">不用凭据</option>
              <option
                v-if="targetForm.credentialRef && !credOptions.some((c) => c.refKey === targetForm.credentialRef)"
                :value="targetForm.credentialRef"
              >
                已配置：{{ targetForm.credentialRef }}
              </option>
              <option v-for="c in credOptions" :key="c.credentialId" :value="c.refKey">
                {{ c.name }}（{{ c.refKey }}）
              </option>
            </select>
          </label>
          <p class="t-hint">凭据只存引用，运行时解密注入；不在目标参数中保存明文。</p>
          <div class="t-grid">
            <BaseInput v-model="targetForm.queue" label="默认队列（可选）" placeholder="DEFAULT" />
            <BaseInput v-model="targetForm.dutyGroup" label="默认值班组（可选）" placeholder="OPS" />
          </div>
          <label class="t-check">
            <input v-model="targetForm.autoResolve" type="checkbox" />
            <span>外部系统关闭工单时，自动把平台工单置为已完成</span>
          </label>
          <BaseInput
            v-if="targetForm.autoResolve"
            v-model="targetForm.resolvedStatus"
            label="外部已解决状态值（可选）"
            placeholder="resolved"
          />
        </template>

        <div class="t-map">
          <div class="t-map-head">
            <b>严重度 → 外部字段映射</b>
            <BaseButton @click="addMapping('severityMap')">添加</BaseButton>
          </div>
          <p class="t-hint">左侧填平台严重度（HIGH / MEDIUM / LOW），右侧填外部系统取值。</p>
          <div v-for="(row, i) in targetForm.severityMap" :key="i" class="t-map-row">
            <BaseInput v-model="row.key" placeholder="HIGH" />
            <BaseInput v-model="row.value" placeholder="P1" />
            <BaseButton type="danger" @click="removeMapping('severityMap', i)">移除</BaseButton>
          </div>
        </div>

        <div class="t-map">
          <div class="t-map-head">
            <b>严重度 → 队列映射（可选）</b>
            <BaseButton @click="addMapping('queueMap')">添加</BaseButton>
          </div>
          <div v-for="(row, i) in targetForm.queueMap" :key="i" class="t-map-row">
            <BaseInput v-model="row.key" placeholder="HIGH" />
            <BaseInput v-model="row.value" placeholder="OPS-HIGH" />
            <BaseButton type="danger" @click="removeMapping('queueMap', i)">移除</BaseButton>
          </div>
        </div>

        <div class="t-map">
          <div class="t-map-head">
            <b>严重度 → 值班组映射（可选）</b>
            <BaseButton @click="addMapping('dutyMap')">添加</BaseButton>
          </div>
          <div v-for="(row, i) in targetForm.dutyMap" :key="i" class="t-map-row">
            <BaseInput v-model="row.key" placeholder="HIGH" />
            <BaseInput v-model="row.value" placeholder="DBA" />
            <BaseButton type="danger" @click="removeMapping('dutyMap', i)">移除</BaseButton>
          </div>
        </div>

        <p v-if="targetFormError" class="t-error">{{ targetFormError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="targetEditOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="targetSaving" @click="saveTarget">
          {{ editingTarget ? '保存修改' : '创建目标' }}
        </BaseButton>
      </template>
    </BaseDrawer>
  </ListPageTemplate>
</template>

<style scoped>
.filter-select {
  height: 32px;
  padding: 0 10px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
  cursor: pointer;
  transition: border-color 150ms ease;
}
.filter-select:hover {
  border-color: var(--line-hi);
}
.filter-select:focus-visible {
  outline: 2px solid var(--focus);
  outline-offset: 1px;
}
.clickable :deep(tbody tr) {
  cursor: pointer;
}
.t-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.t-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.t-item {
  font-size: 12.5px;
  color: var(--txt);
  display: flex;
  align-items: center;
  gap: 8px;
}
.t-item b {
  font-weight: 400;
  color: var(--txt-3);
}
.t-note {
  font-size: 12px;
  color: var(--txt-2);
  line-height: 1.7;
  border-left: 2px solid var(--line-hi);
  padding-left: 10px;
}
.t-sec {
  font-size: 12px;
  color: var(--txt-3);
  border-top: 1px solid var(--line);
  padding-top: 10px;
}
.t-row {
  display: flex;
  gap: 8px;
  align-items: center;
}
.t-row .filter-select {
  flex: 1;
}
.t-flow {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.t-flow li {
  display: flex;
  gap: 10px;
  align-items: baseline;
  font-size: 12px;
  color: var(--txt-2);
  border-bottom: 1px dashed var(--line);
  padding-bottom: 4px;
}
.t-flow b {
  font-weight: 500;
  color: var(--txt);
}
.t-append {
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
  line-height: 1.6;
  resize: vertical;
}
.t-append::placeholder {
  color: var(--txt-3);
}
.t-append:focus {
  outline: 2px solid var(--focus);
  outline-offset: 1px;
}
.t-error {
  font-size: 12px;
  color: var(--sev);
}
.t-target {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.t-target-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.t-hint {
  font-size: 11.5px;
  color: var(--txt-3);
  line-height: 1.6;
}
.t-ok {
  font-size: 12px;
  color: var(--warn);
}
.t-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--txt-2);
}
.t-check {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--txt);
}
.t-map {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
}
.t-map-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 12.5px;
  color: var(--txt);
}
.t-map-row {
  display: grid;
  grid-template-columns: 1fr 1fr auto;
  gap: 8px;
  align-items: end;
}
</style>
