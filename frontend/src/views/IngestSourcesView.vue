<script setup lang="ts">
/* 数据源管理 · 上游接口（M4-56）
 * 外部系统把告警推进来时，用这里的来源编码 + Bearer Token 调用 POST /api/v1/ingest/alerts。
 * Token 只在新建与轮换后明文展示一次，列表只显示掩码。 */
import { computed, onMounted, reactive, ref } from 'vue'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import DataSourceTabs from '@/components/datasource/DataSourceTabs.vue'
import {
  createAlertSource,
  deleteAlertSource,
  fetchAlertSources,
  rotateAlertSourceToken,
  updateAlertSource,
} from '@/api/endpoints'
import type { AlertSourceDto } from '@/api/types'
import { ALERT_SOURCE_TYPE_LABELS, COMMON_STATUS_LABELS } from '@/utils/labels'

import { useActionConfirm } from '@/composables/useActionConfirm'

const ask = useActionConfirm()

const page = ref(1)
const pageSize = 10

const items = ref<AlertSourceDto[]>([])
const loading = ref(false)
const error = ref('')
const actingId = ref<number | null>(null)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    items.value = await fetchAlertSources()
  } catch (e) {
    error.value = msg(e, '接入来源加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

function msg(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}
function fmt(v: string | null): string {
  return v ? v.replace('T', ' ').slice(0, 19) : '—'
}

const columns: TableColumn[] = [
  { key: 'name', title: '来源名称', width: '200px' },
  { key: 'code', title: '来源编码', width: '170px', mono: true },
  { key: 'sourceType', title: '类型', width: '150px' },
  { key: 'status', title: '状态', width: '90px' },
  { key: 'lastReceiveAt', title: '最近接收', width: '180px', mono: true },
  { key: 'received24h', title: '24 小时', width: '90px' },
  { key: 'openEpisodes', title: '未闭环', width: '90px' },
  { key: 'tokenMasked', title: 'Token', width: '150px', mono: true },
  { key: 'actions', title: '操作', width: '250px' },
]

function typeLabel(v: unknown): string {
  const s = String(v ?? '')
  return ALERT_SOURCE_TYPE_LABELS[s] ?? s
}
function statusText(v: unknown): string {
  const s = String(v ?? '')
  return COMMON_STATUS_LABELS[s] ?? s
}

/* ---------- 新建 ---------- */
const createOpen = ref(false)
const saving = ref(false)
const formError = ref('')
const createdToken = ref('')
const createdCode = ref('')
const form = reactive({ name: '', code: '', sourceType: 'WEBHOOK', rateLimitPerMin: '1000' })

function openCreate(): void {
  form.name = ''
  form.code = ''
  form.sourceType = 'WEBHOOK'
  form.rateLimitPerMin = '1000'
  formError.value = ''
  createdToken.value = ''
  createdCode.value = ''
  createOpen.value = true
}

async function submitCreate(): Promise<void> {
  formError.value = ''
  if (!form.name.trim() || !form.code.trim()) {
    formError.value = '来源名称与编码必填'
    return
  }
  saving.value = true
  try {
    const res = await createAlertSource({
      code: form.code.trim(),
      name: form.name.trim(),
      sourceType: form.sourceType,
      rateLimitPerMin: Number(form.rateLimitPerMin) || 1000,
    })
    createdToken.value = res.token ?? ''
    createdCode.value = res.code
    await load()
  } catch (e) {
    formError.value = msg(e, '新建失败')
  } finally {
    saving.value = false
  }
}

/* ---------- 编辑 ---------- */
const editOpen = ref(false)
const editing = ref<AlertSourceDto | null>(null)
const editSaving = ref(false)
const editError = ref('')
const edit = reactive({ name: '', status: 'ACTIVE', rateLimitPerMin: '1000' })

function openEdit(row: AlertSourceDto): void {
  editing.value = row
  edit.name = row.name
  edit.status = row.status
  edit.rateLimitPerMin = String(row.rateLimitPerMin)
  editError.value = ''
  editOpen.value = true
}

const editIsActive = computed({
  get: () => edit.status === 'ACTIVE',
  set: (v: boolean) => {
    edit.status = v ? 'ACTIVE' : 'DISABLED'
  },
})

async function submitEdit(): Promise<void> {
  if (!editing.value) return
  editError.value = ''
  editSaving.value = true
  try {
    await updateAlertSource(editing.value.sourceId, {
      name: edit.name.trim(),
      status: edit.status,
      rateLimitPerMin: Number(edit.rateLimitPerMin) || 1000,
      expectedRevision: editing.value.revision,
    })
    editOpen.value = false
    await load()
  } catch (e) {
    editError.value = msg(e, '保存失败')
  } finally {
    editSaving.value = false
  }
}

/* ---------- 轮换 / 删除 ---------- */
const tokenOpen = ref(false)
const rotatedToken = ref('')
const rotatedCode = ref('')

async function rotate(row: AlertSourceDto): Promise<void> {
  if (!(await ask(`轮换「${row.name}」的 Token？`, '旧 Token 立即失效，上游需要同步更新。', '轮换 Token', true))) return
  actingId.value = row.sourceId
  try {
    const res = await rotateAlertSourceToken(row.sourceId)
    rotatedToken.value = res.token ?? ''
    rotatedCode.value = res.code
    tokenOpen.value = true
    await load()
  } catch (e) {
    window.alert(msg(e, 'Token 轮换失败'))
  } finally {
    actingId.value = null
  }
}

async function remove(row: AlertSourceDto): Promise<void> {
  if (!(await ask(`删除接入来源「${row.name}」？`, '已有事件的来源需先停用。', '删除来源', true))) return
  actingId.value = row.sourceId
  try {
    await deleteAlertSource(row.sourceId)
    await load()
  } catch (e) {
    window.alert(msg(e, '删除失败'))
  } finally {
    actingId.value = null
  }
}

async function copy(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    window.prompt('复制下面的内容', text)
  }
}

const ingestHint = computed(() => {
  const code = createdCode.value || rotatedCode.value || '<来源编码>'
  const token = createdToken.value || rotatedToken.value || '<Token>'
  return [
    'POST /api/v1/ingest/alerts',
    `Authorization: Bearer ${token}`,
    'Content-Type: application/json',
    '',
    `{"source_code":"${code}","items":[{"alert_type":"CPU_HIGH","title":"CPU 使用率过高","triggered_at":"2026-12-09T10:00:00Z","asset_ref":{"external_key":"192.168.27.129"}}]}`,
  ].join('\n')
})
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="数据源管理"
    :total="items.length"
    :page-size="pageSize"
    :loading="loading"
  >
    <template #filters>
      <BaseButton type="primary" @click="openCreate">新建接入来源</BaseButton>
      <BaseButton @click="load">刷新</BaseButton>
    </template>

    <DataSourceTabs active="ingest" />

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="items" row-key="sourceId" :loading="loading">
      <template #cell-name="{ row }">
        <strong>{{ (row as AlertSourceDto).name }}</strong>
      </template>
      <template #cell-sourceType="{ value }">
        <span :title="String(value ?? '')">{{ typeLabel(value) }}</span>
      </template>
      <template #cell-status="{ row }">
        <StatusTag
          :tone="(row as AlertSourceDto).status === 'ACTIVE' ? 'ok' : 'neutral'"
          :text="statusText((row as AlertSourceDto).status)"
        />
      </template>
      <template #cell-lastReceiveAt="{ value }">
        <span class="mono">{{ fmt(value as string | null) }}</span>
      </template>
      <template #cell-tokenMasked="{ value }">
        <span class="mono">{{ value || '—' }}</span>
      </template>
      <template #cell-actions="{ row }">
        <div class="row-actions">
          <BaseButton @click="openEdit(row as AlertSourceDto)">编辑</BaseButton>
          <BaseButton
            :loading="actingId === (row as AlertSourceDto).sourceId"
            @click="rotate(row as AlertSourceDto)"
          >轮换 Token</BaseButton>
          <BaseButton
            type="danger"
            :loading="actingId === (row as AlertSourceDto).sourceId"
            @click="remove(row as AlertSourceDto)"
          >删除</BaseButton>
        </div>
      </template>
      <template #empty>
        <EmptyState text="还没有登记上游来源。点「新建接入来源」拿到 Token 后，上游即可推送告警。" />
      </template>
    </BaseTable>

    <!-- 新建：成功后在同一抽屉展示一次性 Token -->
    <BaseDrawer v-model:open="createOpen" title="新建接入来源" :width="560">
      <template v-if="createdToken">
        <div class="token-box">
          <p class="token-tip">Token 只显示这一次，请立即复制给上游系统。</p>
          <code class="token">{{ createdToken }}</code>
          <div class="token-ops">
            <BaseButton type="primary" @click="copy(createdToken)">复制 Token</BaseButton>
            <BaseButton @click="copy(ingestHint)">复制调用示例</BaseButton>
          </div>
          <pre class="hint">{{ ingestHint }}</pre>
        </div>
      </template>
      <div v-else class="form">
        <BaseInput v-model="form.name" label="来源名称" placeholder="如：生产 Zabbix" />
        <BaseInput v-model="form.code" label="来源编码" placeholder="如：zabbix-prod（唯一，供上游填写）" />
        <label class="field">
          <span class="label">来源类型</span>
          <select v-model="form.sourceType" class="select">
            <option v-for="(text, key) in ALERT_SOURCE_TYPE_LABELS" :key="key" :value="key">{{ text }}</option>
          </select>
        </label>
        <BaseInput v-model="form.rateLimitPerMin" label="每分钟限流" placeholder="1000" />
        <p v-if="formError" class="err">{{ formError }}</p>
      </div>
      <template #footer>
        <template v-if="createdToken">
          <BaseButton type="primary" @click="createOpen = false">完成</BaseButton>
        </template>
        <template v-else>
          <BaseButton @click="createOpen = false">取消</BaseButton>
          <BaseButton type="primary" :loading="saving" @click="submitCreate">创建并生成 Token</BaseButton>
        </template>
      </template>
    </BaseDrawer>

    <!-- 编辑 -->
    <BaseDrawer v-model:open="editOpen" title="编辑接入来源" :width="480">
      <div class="form">
        <BaseInput v-model="edit.name" label="来源名称" />
        <BaseInput v-model="edit.rateLimitPerMin" label="每分钟限流" />
        <div class="switch-field">
          <span>状态</span>
          <BaseSwitch :model-value="editIsActive" aria-label="启用或停用接入来源" @change="(v:boolean)=> (editIsActive = v)" />
          <em>{{ editIsActive ? '启用' : '停用' }}</em>
        </div>
        <p class="hint-line">停用后上游仍可调用，但会被拒绝；Token 不会自动失效，需要时可轮换。</p>
        <p v-if="editError" class="err">{{ editError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="editOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="editSaving" @click="submitEdit">保存</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 轮换后展示 -->
    <BaseDrawer v-model:open="tokenOpen" title="新 Token" :width="560">
      <div class="token-box">
        <p class="token-tip">旧 Token 已失效，请把新 Token 配置到上游（来源编码：{{ rotatedCode }}）。</p>
        <code class="token">{{ rotatedToken }}</code>
        <div class="token-ops">
          <BaseButton type="primary" @click="copy(rotatedToken)">复制 Token</BaseButton>
          <BaseButton @click="copy(ingestHint)">复制调用示例</BaseButton>
        </div>
        <pre class="hint">{{ ingestHint }}</pre>
      </div>
      <template #footer>
        <BaseButton type="primary" @click="tokenOpen = false">完成</BaseButton>
      </template>
    </BaseDrawer>
  </ListPageTemplate>
</template>

<style scoped>
.row-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.label {
  font-size: 12px;
  color: var(--txt-2);
}
.select {
  height: 32px;
  padding: 0 30px 0 10px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
}
.err {
  font-size: 12px;
  color: var(--sev);
}
.hint-line {
  font-size: 12px;
  color: var(--txt-3);
}
.token-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.token-tip {
  font-size: 12.5px;
  color: var(--txt-2);
}
.token {
  display: block;
  padding: 10px 12px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  word-break: break-all;
}
.token-ops {
  display: flex;
  gap: 8px;
}
.hint {
  margin: 0;
  padding: 10px 12px;
  border-radius: 6px;
  background: rgba(0, 0, 0, 0.25);
  border: 1px solid var(--line);
  color: var(--txt-2);
  font-size: 11.5px;
  line-height: 1.6;
  overflow-x: auto;
  white-space: pre;
}
</style>
