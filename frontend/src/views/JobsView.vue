<script setup lang="ts">
/* 任务中心：操作人列 + 删除/批量删除（M4-56 中文化 + 用户反馈迭代）
 * 列：操作人/类型/状态/队列/创建时间/操作；任务号收进详情不占列。
 * 删除仅 PENDING/终态可删（RUNNING/UNKNOWN 后端 JOB-1411 拒绝）。 */
import { computed, onMounted, ref } from 'vue'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import MoreActions from '@/components/ui/MoreActions.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import type { JobDto } from '@/api/types'
import { useJobStore } from '@/stores/job'
import { JOB_QUEUE_LABELS, JOB_STATUS_LABELS, JOB_TYPE_LABELS } from '@/utils/labels'

const store = useJobStore()
const page = ref(1)
const pageSize = 10

const actingId = ref('')
const actionError = ref('')
const actionOk = ref('')

/* 批量选择 */
const selected = ref<Set<number>>(new Set())
const selectedIds = computed(() => [...selected.value])
const hasSelection = computed(() => selectedIds.value.length > 0)
const deletable = (s: string): boolean =>
  ['PENDING', 'SUCCEEDED', 'FAILED', 'CANCELED'].includes(s)

function toggleSelect(id: number): void {
  const next = new Set(selected.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selected.value = next
}

function selectAllPage(): void {
  const all = store.jobs.every((j) => selected.value.has(j.jobId))
  const next = new Set(selected.value)
  for (const j of store.jobs) {
    if (all) next.delete(j.jobId)
    else if (deletable(j.status)) next.add(j.jobId)
  }
  selected.value = next
}

function statusTone(s: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (s === 'SUCCEEDED' || s === 'SUCCESS') return 'ok'
  if (['PENDING', 'RUNNING', 'RETRYING'].includes(s)) return 'warning'
  if (s === 'FAILED') return 'critical'
  return 'neutral'
}

/* 已删除视图（M4-63）：删除改为软删除，误删可在这里恢复 */
const showDeleted = ref(false)

function load(): void {
  selected.value = new Set()
  void store.load(page.value, showDeleted.value)
}
onMounted(load)

function toggleDeleted(next: boolean): void {
  showDeleted.value = next
  page.value = 1
  load()
}

/** 后端以 job_id 为主键（deserialize 后为 jobId） */
const rowId = (row: unknown): string => String((row as JobDto).jobId ?? '')

async function act(id: string, kind: 'retry' | 'cancel' | 'delete' | 'restore'): Promise<void> {
  actingId.value = id
  actionError.value = ''
  actionOk.value = ''
  try {
    if (kind === 'retry') await store.retry(id)
    else if (kind === 'cancel') await store.cancel(id)
    else if (kind === 'restore') {
      await store.restore(id)
      actionOk.value = '已恢复'
    } else {
      await store.remove(id)
      selected.value.delete(Number(id))
      actionOk.value = '已删除'
    }
    await store.load(page.value, showDeleted.value)
  } catch (e) {
    actionError.value = e instanceof Error ? e.message : '操作失败'
  } finally {
    actingId.value = ''
  }
}

const batchBusy = ref(false)

async function batchDelete(): Promise<void> {
  if (!hasSelection.value) return
  batchBusy.value = true
  actionError.value = ''
  actionOk.value = ''
  try {
    const out = await store.removeBatch(selectedIds.value)
    const rej = out.rejected?.length ?? 0
    actionOk.value = rej
      ? `已删除 ${out.deleted.length} 条，${rej} 条不可删（RUNNING/UNKNOWN 需先处理）`
      : `已删除 ${out.deleted.length} 条任务`
    selected.value = new Set()
    await store.load(page.value, showDeleted.value)
  } catch (e) {
    actionError.value = e instanceof Error ? e.message : '批量删除失败'
  } finally {
    batchBusy.value = false
  }
}

const columns = computed<TableColumn[]>(() => {
  const base: TableColumn[] = [
    { key: 'select', title: '', width: '44px' },
    { key: 'createdBy', title: '操作人', width: '120px' },
    { key: 'type', title: '类型', width: '170px' },
    { key: 'status', title: '状态', width: '110px' },
    { key: 'queue', title: '队列', width: '120px' },
    { key: 'createdAt', title: '创建时间', width: '180px', mono: true },
  ]
  if (showDeleted.value) {
    base.push({ key: 'deletedAt', title: '删除时间', width: '180px', mono: true })
  }
  base.push({ key: 'actions', title: '操作', width: '200px' })
  return base
})

function typeLabel(v: unknown): string {
  const s = String(v ?? '')
  return JOB_TYPE_LABELS[s] ?? s
}
function queueLabel(v: unknown): string {
  const s = String(v ?? '')
  return JOB_QUEUE_LABELS[s] ?? s
}
/** 创建时间统一到秒：2026-12-09 12:30:05 */
function fmtTime(v: unknown): string {
  const s = String(v ?? '')
  return s ? s.replace('T', ' ').slice(0, 19) : '—'
}
function operatorName(v: unknown): string {
  const s = String(v ?? '').trim()
  return s || 'system'
}
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="任务中心"
    :total="store.total"
    :page-size="pageSize"
    :loading="store.loading"
    @update:page="load"
  >
    <template #filters>
      <BaseSwitch
        :model-value="showDeleted"
        :label="showDeleted ? '查看已删除任务' : '查看未删除任务'"
        @change="toggleDeleted"
      >
        {{ '已删除' }}
      </BaseSwitch>
      <BaseButton v-if="!showDeleted" @click="selectAllPage">
        {{ selectedIds.length && store.jobs.every((j) => selected.has(j.jobId)) ? '取消全选' : '全选本页' }}
      </BaseButton>
      <BaseButton
        v-if="!showDeleted"
        type="danger"
        :disabled="!hasSelection"
        :loading="batchBusy"
        @click="batchDelete"
      >
        批量删除{{ hasSelection ? `（${selectedIds.length}）` : '' }}
      </BaseButton>
      <BaseButton @click="load">刷新</BaseButton>
    </template>

    <ErrorState v-if="store.error" :text="store.error" @retry="load" />
    <p v-else-if="actionError" class="act-msg act-error" role="alert">{{ actionError }}</p>
    <p v-else-if="actionOk" class="act-msg act-ok">{{ actionOk }}</p>
    <BaseTable v-else :columns="columns" :rows="store.jobs" row-key="publicId" :loading="store.loading" min-width="980px">
      <template #cell-select="{ row }">
        <input
          v-if="!showDeleted"
          type="checkbox"
          :checked="selected.has((row as JobDto).jobId)"
          :disabled="!deletable((row as JobDto).status)"
          :title="deletable((row as JobDto).status) ? '' : 'RUNNING/UNKNOWN 不可删'"
          @click.stop
          @change="toggleSelect((row as JobDto).jobId)"
        />
      </template>
      <template #cell-createdBy="{ value }">
        <span :title="String(value ?? '')">{{ operatorName(value) }}</span>
      </template>
      <template #cell-type="{ value }">
        <span :title="String(value ?? '')">{{ typeLabel(value) }}</span>
      </template>
      <template #cell-status="{ value }">
        <StatusTag
          :tone="statusTone(String(value))"
          :text="JOB_STATUS_LABELS[String(value)] ?? String(value)"
        />
      </template>
      <template #cell-queue="{ value }">
        <span :title="String(value ?? '')">{{ queueLabel(value) }}</span>
      </template>
      <template #cell-createdAt="{ value }">
        <span class="mono">{{ fmtTime(value) }}</span>
      </template>
      <template #cell-deletedAt="{ value }">
        <span class="mono">{{ fmtTime(value) }}</span>
      </template>
      <template #cell-actions="{ row }">
        <div class="row-actions">
          <BaseButton
            v-if="showDeleted"
            :loading="actingId === rowId(row)"
            @click="act(rowId(row), 'restore')"
          >
            恢复
          </BaseButton>
          <template v-else>
            <BaseButton
              v-if="(row as JobDto).status === 'FAILED'"
              :loading="actingId === rowId(row)"
              @click="act(rowId(row), 'retry')"
            >
              重试
            </BaseButton>
            <BaseButton
              v-if="(row as JobDto).status === 'RUNNING' || (row as JobDto).status === 'PENDING'"
              type="danger"
              :loading="actingId === rowId(row)"
              @click="act(rowId(row), 'cancel')"
            >
              取消
            </BaseButton>
            <MoreActions
              v-if="deletable((row as JobDto).status) || ['UNKNOWN'].includes((row as JobDto).status)"
              :actions="[
                { label: '删除', danger: true, hidden: !deletable((row as JobDto).status), onClick: () => act(rowId(row), 'delete') },
              ]"
            />
            <span
              v-if="!['FAILED', 'RUNNING', 'PENDING', 'SUCCEEDED', 'CANCELED'].includes((row as JobDto).status)"
              class="noop"
            >—</span>
          </template>
        </div>
      </template>
      <template #empty>
        <EmptyState :text="showDeleted ? '没有已删除的任务' : '暂无任务记录'" />
      </template>
    </BaseTable>
  </ListPageTemplate>
</template>

<style scoped>
.row-actions {
  display: flex;
  gap: 6px;
  align-items: center;
}
.act-msg {
  font-size: 12px;
  margin: 0 0 10px;
}
.act-error {
  color: var(--sev);
}
.act-ok {
  color: var(--ok);
}
.noop {
  color: var(--txt-3);
}
</style>
