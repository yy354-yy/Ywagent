<script setup lang="ts">
/* M4-14 图谱管理：Neo4j 连接列表 / 新建编辑 / 存前试连 / 默认连接切换
 * 后端：core/api/v1/graph_connections.py；密码只进密钥库，编辑留空表示不修改 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import DataSourceTabs from '@/components/datasource/DataSourceTabs.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import { GRAPH_CONNECTION_STATUS_LABELS, labelOf } from '@/utils/labels'
import {
  activateGraphConnection,
  createGraphConnection,
  deleteGraphConnection,
  fetchGraphBuilds,
  fetchGraphConnections,
  testGraphConnection,
  testGraphConnectionParams,
  updateGraphConnection,
} from '@/api/endpoints'
import type {
  GraphBuildDto,
  GraphConnectionDto,
  GraphConnectionPatchBody,
  GraphConnectionTestResult,
} from '@/api/types'

const items = ref<GraphConnectionDto[]>([])
const loading = ref(false)
const error = ref('')
const toast = useToastStore()
const actingId = ref<number | null>(null)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    items.value = await fetchGraphConnections()
  } catch (e) {
    error.value = message(e, '连接列表加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

function fmt(value: string | null): string {
  return value ? value.replace('T', ' ').slice(0, 19) : '—'
}

const columns: TableColumn[] = [
  { key: 'name', title: '连接名称' },
  { key: 'uri', title: '地址', mono: true },
  { key: 'database', title: '数据库', mono: true },
  { key: 'username', title: '账号', mono: true },
  { key: 'isDefault', title: '运行期', width: '90px' },
  { key: 'status', title: '状态', width: '90px' },
  { key: 'lastTest', title: '最近测试', width: '190px' },
  { key: 'actions', title: '操作', width: '250px' },
]

/* ---------- 新建 / 编辑 ---------- */
const editorOpen = ref(false)
const editing = ref<GraphConnectionDto | null>(null)
const saving = ref(false)
const formError = ref('')
const probe = ref<GraphConnectionTestResult | null>(null)
const probing = ref(false)
const builds = ref<GraphBuildDto[]>([])

const form = reactive({
  name: '',
  uri: 'bolt://',
  username: 'neo4j',
  password: '',
  database: 'neo4j',
  defaultBuildId: '',
  makeDefault: false,
  status: 'ACTIVE' as 'ACTIVE' | 'DISABLED',
})

const isEdit = computed(() => editing.value !== null)

async function loadBuilds(): Promise<void> {
  try {
    const page = await fetchGraphBuilds(1, 50, 'READY')
    builds.value = page.items
  } catch {
    builds.value = []
  }
}

function resetForm(): void {
  form.name = ''
  form.uri = 'bolt://'
  form.username = 'neo4j'
  form.password = ''
  form.database = 'neo4j'
  form.defaultBuildId = ''
  form.makeDefault = false
  form.status = 'ACTIVE'
  probe.value = null
  formError.value = ''
}

async function openCreate(): Promise<void> {
  editing.value = null
  resetForm()
  await loadBuilds()
  editorOpen.value = true
}

async function openEdit(row: GraphConnectionDto): Promise<void> {
  editing.value = row
  probe.value = null
  formError.value = ''
  form.name = row.name
  form.uri = row.uri
  form.username = row.username
  form.password = ''
  form.database = row.database ?? ''
  form.defaultBuildId = row.defaultBuildId == null ? '' : String(row.defaultBuildId)
  form.makeDefault = row.isDefault
  form.status = row.status
  await loadBuilds()
  editorOpen.value = true
}

async function runProbe(): Promise<void> {
  formError.value = ''
  probe.value = null
  if (!form.uri.trim()) {
    formError.value = '请填写连接地址'
    return
  }
  probing.value = true
  try {
    if (form.password) {
      probe.value = await testGraphConnectionParams({
        uri: form.uri.trim(),
        username: form.username.trim() || 'neo4j',
        password: form.password,
        database: form.database.trim() || null,
      })
    } else if (editing.value) {
      const result = await testGraphConnection(editing.value.connectionId)
      probe.value = result.test
      await load()
    } else {
      formError.value = '首次配置请填写密码后再测试'
    }
  } catch (e) {
    formError.value = message(e, '连接测试失败')
  } finally {
    probing.value = false
  }
}

async function save(): Promise<void> {
  formError.value = ''
  if (!form.name.trim()) {
    formError.value = '请填写连接名称'
    return
  }
  if (!form.uri.trim()) {
    formError.value = '请填写连接地址'
    return
  }
  if (!isEdit.value && !form.password) {
    formError.value = '首次配置请填写密码'
    return
  }
  saving.value = true
  try {
    const buildId = form.defaultBuildId ? Number(form.defaultBuildId) : null
    if (editing.value) {
      const patch: GraphConnectionPatchBody = {
        name: form.name.trim(),
        uri: form.uri.trim(),
        username: form.username.trim() || 'neo4j',
        database: form.database.trim() || null,
        defaultBuildId: buildId,
        status: form.status,
        expectedRevision: editing.value.revision,
      }
      if (form.password) patch.password = form.password
      await updateGraphConnection(editing.value.connectionId, patch)
      toast.success(`连接已更新：${form.name.trim()}`)
    } else {
      await createGraphConnection({
        name: form.name.trim(),
        uri: form.uri.trim(),
        username: form.username.trim() || 'neo4j',
        password: form.password,
        database: form.database.trim() || null,
        defaultBuildId: buildId,
        makeDefault: form.makeDefault,
      })
      toast.success(`连接已创建：${form.name.trim()}`)
    }
    editorOpen.value = false
    await load()
  } catch (e) {
    formError.value = message(e, '保存失败')
  } finally {
    saving.value = false
  }
}

/* ---------- 行操作 ---------- */
async function activate(row: GraphConnectionDto): Promise<void> {
  actingId.value = row.connectionId
  try {
    await activateGraphConnection(row.connectionId)
    toast.success(`已切换运行期连接：${row.name}（新请求即时生效）`)
    await load()
  } catch (e) {
    toast.error(message(e, '切换失败'))
  } finally {
    actingId.value = null
  }
}

async function runTest(row: GraphConnectionDto): Promise<void> {
  actingId.value = row.connectionId
  try {
    const result = await testGraphConnection(row.connectionId)
    if (result.test.ok) {
      toast.success(`连接测试通过：${row.name}（${result.test.latencyMs} ms）`)
    } else {
      toast.error(`连接测试失败：${result.test.error ?? '目标不可达'}`)
    }
    await load()
  } catch (e) {
    toast.error(message(e, '连接测试失败'))
  } finally {
    actingId.value = null
  }
}

async function remove(row: GraphConnectionDto): Promise<void> {
  if (!window.confirm(`删除连接「${row.name}」？运行期默认连接需先切换到其他连接。`)) return
  try {
    await deleteGraphConnection(row.connectionId)
    toast.success(`连接已删除：${row.name}`)
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  }
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">数据源管理 · 图数据库</p>
        <h1 class="page-title">图数据库连接</h1>
              </div>
      <BaseButton type="primary" @click="openCreate">新建连接</BaseButton>
    </header>

    <DataSourceTabs active="graph" />

    <div class="toolbar">
      <BaseButton :disabled="loading" @click="load">刷新</BaseButton>
      <span class="total">共 {{ items.length }} 个连接</span>
    </div>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="items" :loading="loading" row-key="connectionId">
      <template #cell-uri="{ value }"><span class="mono">{{ value }}</span></template>
      <template #cell-database="{ value }"><span class="mono">{{ value || '默认' }}</span></template>
      <template #cell-isDefault="{ value }">
        <StatusTag :tone="value ? 'ok' : 'neutral'" :text="value ? '默认' : '备用'" />
      </template>
      <template #cell-status="{ value }">
        <StatusTag :tone="value === 'ACTIVE' ? 'ok' : 'neutral'" :text="labelOf(GRAPH_CONNECTION_STATUS_LABELS, value)" />
      </template>
      <template #cell-lastTest="{ row }">
        <span v-if="(row as GraphConnectionDto).lastTestAt" class="test-cell">
          <StatusTag
            :tone="(row as GraphConnectionDto).lastTestOk ? 'ok' : 'critical'"
            :text="(row as GraphConnectionDto).lastTestOk ? '通过' : '失败'"
          />
          <span class="mono">{{ fmt((row as GraphConnectionDto).lastTestAt) }}</span>
        </span>
        <span v-else class="muted">未测试</span>
      </template>
      <template #cell-actions="{ row }">
        <span class="ops">
          <BaseButton
            v-if="!(row as GraphConnectionDto).isDefault"
            :loading="actingId === (row as GraphConnectionDto).connectionId"
            @click.stop="activate(row as GraphConnectionDto)"
          >设为默认</BaseButton>
          <BaseButton
            :loading="actingId === (row as GraphConnectionDto).connectionId"
            @click.stop="runTest(row as GraphConnectionDto)"
          >测试</BaseButton>
          <BaseButton @click.stop="openEdit(row as GraphConnectionDto)">编辑</BaseButton>
          <BaseButton type="danger" @click.stop="remove(row as GraphConnectionDto)">删除</BaseButton>
        </span>
      </template>
    </BaseTable>

    <!-- 新建 / 编辑：表单化连接配置 -->
    <BaseDrawer
      v-model:open="editorOpen"
      :title="editing ? `编辑连接 · ${editing.name}` : '新建 Neo4j 连接'"
      :width="640"
    >
      <div class="form">
        <BaseInput v-model="form.name" label="连接名称" placeholder="如：生产图谱" />
        <BaseInput v-model="form.uri" label="连接地址" placeholder="bolt://host:7687 或 http://host:7474" />
        <p class="hint">
          Bolt：bolt / bolt+s / bolt+ssc / neo4j / neo4j+s / neo4j+ssc；
          HTTP：http / https（走 Neo4j HTTP 接口，端口按部署填，默认 7474）
        </p>

        <div class="grid-2">
          <BaseInput v-model="form.username" label="账号" placeholder="neo4j" />
          <BaseInput v-model="form.database" label="数据库（可选）" placeholder="neo4j" />
        </div>

        <BaseInput
          v-model="form.password"
          type="password"
          label="密码"
          :placeholder="editing ? '留空表示不修改' : '写入密钥库，不在连接表保存明文'"
          autocomplete="new-password"
        />

        <label class="select-field">
          <span>默认图谱（拓扑浏览使用，可选）</span>
          <select v-model="form.defaultBuildId">
            <option value="">不指定（使用当前发布版本）</option>
            <option v-for="build in builds" :key="build.buildId" :value="String(build.buildId)">
              #{{ build.buildId }} · {{ build.publicId }} · {{ build.nodeCount }} 节点
            </option>
          </select>
        </label>

        <label v-if="!isEdit" class="check-row">
          <input v-model="form.makeDefault" type="checkbox" />
          <span>创建后设为运行期默认连接</span>
        </label>
        <div v-else class="switch-field">
          <span>状态</span>
          <BaseSwitch
            :model-value="form.status === 'ACTIVE'"
            label="图谱连接启用状态"
            @change="(v: boolean) => (form.status = v ? 'ACTIVE' : 'DISABLED')"
          />
          <em>{{ form.status === 'ACTIVE' ? '启用' : '停用' }}</em>
        </div>

        <p class="hint">
          当前运行期连接：{{ items.find((i) => i.isDefault)?.name ?? '未设置（回落环境变量）' }}；
          切换连接不会迁移图谱数据，只改变后续请求使用的地址。
        </p>

        <div v-if="probe" class="probe" :class="{ 'is-ok': probe.ok, 'is-bad': !probe.ok }">
          <strong>{{ probe.ok ? '连接测试通过' : '连接测试失败' }}</strong>
          <span class="mono">耗时 {{ probe.latencyMs }} ms</span>
          <p v-if="probe.error">{{ probe.error }}</p>
        </div>
        <p v-if="formError" class="error-text">{{ formError }}</p>
      </div>
      <template #footer>
        <BaseButton :loading="probing" @click="runProbe">测试连接</BaseButton>
        <BaseButton @click="editorOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="save">
          {{ editing ? '保存修改' : '创建连接' }}
        </BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 100%;
}
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 0 0 10px;
  border-bottom: 1px solid var(--border-subtle);
}
.total,
.muted {
  font-size: 12px;
  color: var(--txt-3);
}
.mono {
  font-family: var(--font-mono);
}
.ops {
  display: flex;
  gap: 6px;
  flex-wrap: nowrap;
}
.test-cell {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.grid-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.select-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--txt-2);
}
.select-field select {
  height: 32px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
}
.check-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--txt-2);
}
.hint {
  font-size: 12px;
  color: var(--txt-3);
  line-height: 1.6;
}
.error-text {
  font-size: 12px;
  color: var(--sev);
}
.probe {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  font-size: 12.5px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.probe.is-ok {
  border-color: var(--ok);
}
.probe.is-bad {
  border-color: var(--sev);
}
.probe p {
  margin: 0;
  color: var(--txt-2);
  word-break: break-all;
}
</style>
