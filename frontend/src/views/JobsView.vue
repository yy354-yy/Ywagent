<script setup lang="ts">
/* M1-FE-03 · 任务页：列表 + 重试/取消按钮 + 对账对话框（expected_revision / conclusion / basis）
 * 冲突 COMMON-1409 → ErrorState「他人已更新，请刷新后重试」 */
import { onMounted, ref } from 'vue'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { ApiClientError } from '@/api/client'
import type { JobDto } from '@/api/types'
import { useJobStore } from '@/stores/job'
import { JOB_STATUS_LABELS } from '@/utils/labels'

const store = useJobStore()
const page = ref(1)
const pageSize = 20

const selected = ref<JobDto | null>(null)
const dialogOpen = ref(false)
const conclusion = ref('')
const basis = ref('')
const actingId = ref('')
const acting = ref(false)
const actionError = ref('')
const conflict = ref(false)

const STATUS_TEXT: Record<string, string> = JOB_STATUS_LABELS

function statusTone(s: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (s === 'SUCCEEDED' || s === 'SUCCESS') return 'ok'
  if (['PENDING', 'RUNNING', 'RETRYING'].includes(s)) return 'warning'
  if (s === 'FAILED') return 'critical'
  return 'neutral'
}

function load(): void {
  void store.load(page.value)
}
onMounted(load)

/** 后端以 job_id 为主键（deserialize 后为 jobId） */
const rowId = (row: unknown): string => String((row as JobDto).jobId ?? '')

async function act(id: string, kind: 'retry' | 'cancel'): Promise<void> {
  actingId.value = id
  actionError.value = ''
  conflict.value = false
  try {
    if (kind === 'retry') await store.retry(id)
    else await store.cancel(id)
  } catch (e) {
    actionError.value = e instanceof Error ? e.message : '操作失败'
  } finally {
    actingId.value = ''
  }
}

function openReconcile(row: unknown): void {
  selected.value = row as JobDto
  conclusion.value = ''
  basis.value = ''
  actionError.value = ''
  conflict.value = false
  dialogOpen.value = true
}

async function reloadAfterConflict(): Promise<void> {
  if (!selected.value) return
  acting.value = true
  try {
    await store.refreshOne(String(selected.value.jobId))
    const fresh = store.jobs.find((j) => j.jobId === selected.value?.jobId)
    if (fresh) selected.value = fresh
    conflict.value = false
  } finally {
    acting.value = false
  }
}

async function submitReconcile(): Promise<void> {
  if (!selected.value || !conclusion.value || !basis.value) {
    actionError.value = '请填写结论与依据'
    return
  }
  acting.value = true
  actionError.value = ''
  conflict.value = false
  try {
    // expectedRevision 随对账表单隐藏提交（乐观锁 CAS）
    await store.reconcile(String(selected.value.jobId), {
      expectedRevision: selected.value.revision,
      conclusion: conclusion.value,
      basis: basis.value,
    })
    dialogOpen.value = false
    await store.load(page.value)
  } catch (e) {
    if (e instanceof ApiClientError && e.code === 'COMMON-1409') conflict.value = true
    else actionError.value = e instanceof Error ? e.message : '对账提交失败'
  } finally {
    acting.value = false
  }
}

const columns: TableColumn[] = [
  { key: 'publicId', title: '任务号', width: '220px', mono: true },
  { key: 'type', title: '类型', width: '180px', mono: true },
  { key: 'status', title: '状态', width: '110px' },
  { key: 'queue', title: '队列', width: '110px', mono: true },
  { key: 'attempts', title: '尝试', width: '80px' },
  { key: 'createdAt', title: '创建时间', width: '170px', mono: true },
  { key: 'duration', title: '耗时', width: '100px' },
  { key: 'errorSummary', title: '错误信息' },
  { key: 'actions', title: '操作', width: '220px' },
]

/** 耗时由 started_at/finished_at 计算（后端不直接返回 duration_ms） */
function durationOf(job: JobDto): string {
  if (!job.startedAt) return '—'
  const end = job.finishedAt ? Date.parse(job.finishedAt) : Date.now()
  const start = Date.parse(job.startedAt)
  if (Number.isNaN(start) || Number.isNaN(end)) return '—'
  const ms = Math.max(0, end - start)
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="任务列表"
    :total="store.total"
    :page-size="pageSize"
    :loading="store.loading"
    @update:page="load"
  >
    <template #filters>
      <BaseButton @click="load">刷新</BaseButton>
    </template>

    <ErrorState v-if="store.error" :text="store.error" @retry="load" />
    <p v-else-if="actionError && !conflict" class="act-error" role="alert">{{ actionError }}</p>
    <BaseTable v-else :columns="columns" :rows="store.jobs" row-key="publicId" :loading="store.loading">
      <template #cell-status="{ value }">
        <StatusTag :tone="statusTone(String(value))" :text="STATUS_TEXT[String(value)] ?? String(value)" />
      </template>
      <template #cell-attempts="{ row }">
        <span class="mono">{{ (row as JobDto).attempts ?? 0 }}/{{ (row as JobDto).maxAttempts ?? '—' }}</span>
      </template>
      <template #cell-duration="{ row }">
        <span class="mono">{{ durationOf(row as JobDto) }}</span>
      </template>
      <template #cell-actions="{ row }">
        <div class="row-actions">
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
          <BaseButton v-if="(row as JobDto).status === 'FAILED'" @click="openReconcile(row)">对账</BaseButton>
        </div>
      </template>
      <template #empty>
        <EmptyState text="无任务记录" />
      </template>
    </BaseTable>

    <!-- 对账对话框（抽屉承载）：expected_revision 隐藏提交 + conclusion + basis -->
    <BaseDrawer v-model:open="dialogOpen" :title="`对账 · ${selected?.publicId ?? ''}`" :width="460">
      <template v-if="conflict">
        <ErrorState
          text="他人已更新，请刷新后重试"
          detail="对账提交遇到修订冲突（COMMON-1409），重新加载后将获取最新修订号"
          :retrying="acting"
          retry-text="重新加载"
          @retry="reloadAfterConflict"
        />
      </template>
      <div v-else class="rc-form">
        <label class="rc-field">
          <span class="rc-label">结论</span>
          <textarea v-model="conclusion" rows="3" placeholder="对账结论（内部与外部状态一致性判定）" />
        </label>
        <label class="rc-field">
          <span class="rc-label">依据</span>
          <textarea v-model="basis" rows="3" placeholder="外部回执 / 回读记录等依据" />
        </label>
        <input type="hidden" name="expected_revision" :value="selected?.revision ?? 0" />
        <p class="rc-hint">提交携带当前修订号 expected_revision，冲突时返回 COMMON-1409。</p>
        <p v-if="actionError" class="rc-error">{{ actionError }}</p>
      </div>
      <template v-if="!conflict" #footer>
        <BaseButton @click="dialogOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="acting" @click="submitReconcile">提交对账</BaseButton>
      </template>
    </BaseDrawer>
  </ListPageTemplate>
</template>

<style scoped>
.row-actions {
  display: flex;
  gap: 6px;
}
.act-error {
  font-size: 12px;
  color: var(--sev);
}
.rc-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.rc-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.rc-label {
  font-size: 12px;
  color: var(--txt-2);
}
.rc-field textarea {
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
  line-height: 1.6;
  resize: vertical;
}
.rc-field textarea::placeholder {
  color: var(--txt-3);
}
.rc-field textarea:focus {
  outline: 2px solid var(--focus);
  outline-offset: 1px;
}
.rc-hint {
  font-size: 12px;
  color: var(--txt-3);
}
.rc-error {
  font-size: 12px;
  color: var(--sev);
}
</style>
