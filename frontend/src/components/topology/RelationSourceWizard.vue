<script setup lang="ts">
/* 图谱关系接入向导（M4-21）：选数据源 → 选表/字段 → 预览 → 保存并构建。
 * 后端：/api/v1/topology/relation-sources（配置不落业务数据行）。 */
import { computed, reactive, ref, watch } from 'vue'
import BaseModal from '@/components/ui/BaseModal.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import GraphEchart from '@/components/topology/GraphEchart.vue'
import {
  buildRelationSource,
  createRelationSource,
  fetchDatasourceColumns,
  fetchDatasourceTables,
  previewDatasource,
  previewRelationDraft,
  updateRelationSource,
} from '@/api/endpoints'
import type {
  DatasourceDto,
  GraphRelationPreviewDto,
  GraphRelationSourceDto,
} from '@/api/types'
import { ASSET_TYPE_LABELS, RELATION_TYPE_LABELS, labelOf } from '@/utils/labels'

const open = defineModel<boolean>('open', { default: false })
const props = withDefaults(defineProps<{
  datasources: DatasourceDto[]
  editing?: GraphRelationSourceDto | null
}>(), { editing: null })
const emit = defineEmits<{ (e: 'done', name: string): void }>()

/* 预览图（ECharts 力导向）：资产=节点（标 新建/复用），关系=边（标关系类型） */
const previewNodes = computed(() => (preview.value?.assets ?? []).map((a) => ({
  id: a.externalKey,
  name: a.name || a.externalKey,
  group: ASSET_TYPE_LABELS[a.assetType] ?? a.assetType,
  badge: a.action === 'NEW' ? '新建' : (a.action === 'REUSE' ? '复用' : undefined),
})))
const previewLinks = computed(() => (preview.value?.relations ?? []).map((r) => ({
  source: r.from,
  target: r.to,
  label: labelOf(RELATION_TYPE_LABELS, r.type),
})))

const step = ref(1)
const busy = ref(false)
const previewing = ref(false)
const error = ref('')
const notice = ref('')

const form = reactive({
  name: '',
  datasourceId: '',
  table: '',
  limit: '200',
  httpUrl: '',
  rowPath: '',
  fromField: '',
  toField: '',
  type: 'DEPENDS_ON',
  useTypeField: false,
  typeField: '',
  assetType: 'Service',
  environment: 'production',
  sourceType: 'relation_source',
  fromNameField: '',
  toNameField: '',
  publish: true,
})

const tables = ref<Array<{ schema: string; name: string }>>([])
const columns = ref<string[]>([])
const preview = ref<GraphRelationPreviewDto | null>(null)
const loadingMeta = ref(false)
const metaError = ref('')

const selected = computed(() => props.datasources.find(
  (d) => String(d.datasourceId) === form.datasourceId) ?? null)
const isTable = computed(() => selected.value?.type === 'TABLE')
const canNext = computed(() => {
  if (step.value === 1) {
    return Boolean(form.datasourceId) && Boolean(form.name.trim())
  }
  if (step.value === 2) {
    if (!form.fromField || !form.toField) return false
    if (form.useTypeField && !form.typeField) return false
    return isTable.value ? Boolean(form.table) : true
  }
  return true
})
const tableOptions = computed(() => tables.value.map(
  (t) => ({ value: `${t.schema}.${t.name}`, label: `${t.schema}.${t.name}` })))

function msg(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

function reset(): void {
  step.value = 1
  error.value = ''
  notice.value = ''
  preview.value = null
  tables.value = []
  columns.value = []
  metaError.value = ''
  Object.assign(form, {
    name: '', datasourceId: '', table: '', limit: '200', httpUrl: '', rowPath: '',
    fromField: '', toField: '', type: 'DEPENDS_ON', useTypeField: false,
    typeField: '', assetType: 'Service', environment: 'production',
    sourceType: 'relation_source', fromNameField: '', toNameField: '', publish: true,
  })
}

function loadEditing(): void {
  const row = props.editing
  if (!row) return
  reset()
  hydrating = true  // 回显期间抑制 datasourceId/table watch 清空
  const cfg = (row.configJson || {}) as Record<string, unknown>
  const map = (row.mappingJson || {}) as Record<string, unknown>
  form.name = row.name
  form.datasourceId = String(row.datasourceId)
  form.table = String(cfg.table || '')
  form.limit = String(cfg.limit || 200)
  form.httpUrl = String(cfg.url || '')
  form.rowPath = String(cfg.rowPath || '')
  form.fromField = String(map.fromField || '')
  form.toField = String(map.toField || '')
  form.type = String(map.type || 'DEPENDS_ON')
  form.useTypeField = Boolean(map.typeField)
  form.typeField = String(map.typeField || '')
  form.assetType = String(map.assetType || 'Service')
  form.environment = String(map.environment || 'production')
  form.sourceType = String(map.sourceType || 'relation_source')
  form.fromNameField = String(map.fromNameField || '')
  form.toNameField = String(map.toNameField || '')
  step.value = 2
}

let hydrating = false  // 编辑回显期间抑制 watch 清空（否则映射字段必然丢失）

watch(open, (value) => {
  if (value) {
    if (props.editing) loadEditing()
    else reset()
  }
})

async function loadColumnsFor(value: string): Promise<void> {
  if (!value || !selected.value) return
  const [schema, ...rest] = value.split('.')
  const table = rest.join('.')
  if (!schema || !table) return
  loadingMeta.value = true
  metaError.value = ''
  try {
    const data = await fetchDatasourceColumns(selected.value.datasourceId, schema, table)
    columns.value = data.columns.map((c) => c.name)
  } catch (e) {
    metaError.value = msg(e, '读取字段失败')
  } finally {
    loadingMeta.value = false
  }
}

watch(() => form.datasourceId, async (value) => {
  tables.value = []
  columns.value = []
  preview.value = null
  if (!hydrating) {
    form.table = ''
    form.fromField = ''
    form.toField = ''
  }
  if (!value) return
  loadingMeta.value = true
  metaError.value = ''
  try {
    const ds = props.datasources.find((d) => String(d.datasourceId) === value)
    if (!ds) return
    if (ds.type === 'TABLE') {
      const data = await fetchDatasourceTables(ds.datasourceId)
      tables.value = data.tables
      if (!data.tables.length) metaError.value = '该库没有可读的表，检查账号权限或库名'
      // 编辑回显：手动加载已保存表的字段（table watch 被 hydrating 抑制）
      if (hydrating && form.table) await loadColumnsFor(form.table)
    } else if (ds.type === 'HTTP') {
      const sample = await previewDatasource(ds.datasourceId)
      columns.value = sample.columns ?? []
    } else {
      metaError.value = '对象存储不支持关系接入，请选择库表或接口数据源'
    }
  } catch (e) {
    metaError.value = msg(e, '读取表结构失败，请检查连接与账号权限')
  } finally {
    loadingMeta.value = false
    if (hydrating) hydrating = false  // 回显完成，恢复正常 watch 行为
  }
})

watch(() => form.table, async (value) => {
  if (hydrating) return
  columns.value = []
  form.fromField = ''
  form.toField = ''
  preview.value = null
  await loadColumnsFor(value)
})

// 映射/取数配置变化 → 旧预览失效（避免步骤 3 展示与实际构建不一致）
watch(
  () => [
    form.fromField, form.toField, form.type, form.useTypeField, form.typeField,
    form.assetType, form.httpUrl, form.rowPath, form.limit, form.table,
  ],
  () => {
    if (!hydrating) preview.value = null
  },
)

function configJson(): Record<string, unknown> {
  const limit = Number(form.limit) || 200
  if (isTable.value) return { table: form.table, limit }
  return {
    ...(form.httpUrl.trim() ? { url: form.httpUrl.trim() } : {}),
    ...(form.rowPath.trim() ? { rowPath: form.rowPath.trim() } : {}),
    limit,
  }
}

function mappingJson(): Record<string, unknown> {
  return {
    fromField: form.fromField,
    toField: form.toField,
    ...(form.useTypeField ? { typeField: form.typeField } : { type: form.type }),
    assetType: form.assetType,
    environment: form.environment || 'default',
    sourceType: form.sourceType || 'relation_source',
    ...(form.fromNameField.trim() ? { fromNameField: form.fromNameField.trim() } : {}),
    ...(form.toNameField.trim() ? { toNameField: form.toNameField.trim() } : {}),
  }
}

async function runPreview(): Promise<void> {
  if (!canNext.value) return
  previewing.value = true
  error.value = ''
  notice.value = ''
  try {
    preview.value = await previewRelationDraft({
      datasourceId: Number(form.datasourceId),
      configJson: configJson(),
      mappingJson: mappingJson(),
      name: form.name || '草稿',
    })
    step.value = 3
  } catch (e) {
    error.value = msg(e, '预览失败，请检查数据源与字段映射')
  } finally {
    previewing.value = false
  }
}

async function saveAndBuild(): Promise<void> {
  if (!preview.value?.readyToBuild) return
  busy.value = true
  error.value = ''
  try {
    let id = props.editing?.relationSourceId ?? 0
    const body = {
      name: form.name.trim(),
      datasourceId: Number(form.datasourceId),
      configJson: configJson(),
      mappingJson: mappingJson(),
    }
    if (id) {
      await updateRelationSource(id, {
        ...body,
        expectedRevision: props.editing?.revision ?? 1,
      })
    } else {
      const created = await createRelationSource(body)
      id = created.relationSourceId
    }
    const built = await buildRelationSource(id, form.publish)
    notice.value = `构建 ${built.bizNo ?? built.buildId} 完成：${built.nodeCount} 节点 / ${built.edgeCount} 边`
    emit('done', form.name.trim())
    open.value = false
  } catch (e) {
    error.value = msg(e, '保存或构建失败')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <BaseModal
    v-model:open="open"
    :title="props.editing ? '编辑关系接入' : '新建关系接入'"
    description="从库表或接口读取“起点-终点-关系”，生成可发布的图谱边；不保存业务数据行"
    :width="960"
  >
    <nav class="steps" aria-label="关系接入步骤">
      <button type="button" :class="{ active: step === 1, done: step > 1 }" @click="step = 1">
        <span>1</span><b>选择数据源</b><small>库表或接口</small>
      </button>
      <button type="button" :class="{ active: step === 2, done: step > 2 }" :disabled="step < 1" @click="canNext && (step = 2)">
        <span>2</span><b>字段映射</b><small>起点 / 终点 / 关系</small>
      </button>
      <button type="button" :class="{ active: step === 3 }" :disabled="!preview" @click="step = 3">
        <span>3</span><b>预览并构建</b><small>确认后发布</small>
      </button>
    </nav>

    <section v-if="step === 1" class="pane">
      <div class="grid">
        <BaseInput v-model="form.name" label="关系名称" placeholder="如：CMDB 依赖关系" />
        <label class="field">
          <span>数据源</span>
          <select v-model="form.datasourceId">
            <option value="">请选择数据源</option>
            <option
              v-for="ds in props.datasources.filter((d) => d.type !== 'OBJECT')"
              :key="ds.datasourceId"
              :value="String(ds.datasourceId)"
            >
              {{ ds.name }} · {{ ds.type === 'TABLE' ? '库表' : '接口' }}
            </option>
          </select>
        </label>
        <label v-if="isTable" class="field">
          <span>表</span>
          <select v-model="form.table" :disabled="loadingMeta || !tables.length">
            <option value="">{{ loadingMeta ? '读取中…' : '请选择表' }}</option>
            <option v-for="t in tableOptions" :key="t.value" :value="t.value">{{ t.label }}</option>
          </select>
        </label>
        <label v-else-if="selected?.type === 'HTTP'" class="field">
          <span>接口地址（留空用数据源配置）</span>
          <input v-model="form.httpUrl" type="text" placeholder="https://api.example.com/deps" />
        </label>
        <BaseInput v-model="form.limit" label="最多读取行数" placeholder="200" />
      </div>
      <p v-if="metaError" class="err" role="alert">{{ metaError }}</p>
      <p class="hint">只读元数据：选表时只读取表名与字段，不读取业务行；预览时才取样，最多 500 行。</p>
    </section>

    <section v-else-if="step === 2" class="pane">
      <div class="grid">
        <label class="field">
          <span>起点字段</span>
          <select v-if="columns.length" v-model="form.fromField">
            <option value="">请选择字段</option>
            <option v-for="c in columns" :key="c" :value="c">{{ c }}</option>
          </select>
          <input v-else v-model="form.fromField" type="text" placeholder="如：source_id" />
        </label>
        <label class="field">
          <span>终点字段</span>
          <select v-if="columns.length" v-model="form.toField">
            <option value="">请选择字段</option>
            <option v-for="c in columns" :key="c" :value="c">{{ c }}</option>
          </select>
          <input v-else v-model="form.toField" type="text" placeholder="如：target_id" />
        </label>
        <label class="field">
          <span>关系类型</span>
          <select v-model="form.type" :disabled="form.useTypeField">
            <option v-for="(label, value) in RELATION_TYPE_LABELS" :key="value" :value="value">
              {{ label }}（{{ value }}）
            </option>
          </select>
        </label>
        <label class="field">
          <span>节点类型</span>
          <select v-model="form.assetType">
            <option v-for="(label, value) in ASSET_TYPE_LABELS" :key="value" :value="value">
              {{ label }}（{{ value }}）
            </option>
          </select>
        </label>
        <BaseInput v-model="form.environment" label="环境" placeholder="production" />
        <BaseInput v-model="form.sourceType" label="资产来源标识" placeholder="cmdb" />
      </div>
      <label class="check">
        <input v-model="form.useTypeField" type="checkbox" />
        <span>关系类型来自行内字段（同一张表混合多种关系时使用）</span>
      </label>
      <div v-if="form.useTypeField" class="grid">
        <label class="field">
          <span>关系类型字段</span>
          <select v-if="columns.length" v-model="form.typeField">
            <option value="">请选择字段</option>
            <option v-for="c in columns" :key="c" :value="c">{{ c }}</option>
          </select>
          <input v-else v-model="form.typeField" type="text" placeholder="如：rel_type" />
        </label>
      </div>
      <details class="advanced">
        <summary>高级：节点显示名</summary>
        <div class="grid">
          <label class="field">
            <span>起点名称字段（可选）</span>
            <select v-if="columns.length" v-model="form.fromNameField">
              <option value="">默认用起点值</option>
              <option v-for="c in columns" :key="c" :value="c">{{ c }}</option>
            </select>
            <input v-else v-model="form.fromNameField" type="text" placeholder="src_name" />
          </label>
          <label class="field">
            <span>终点名称字段（可选）</span>
            <select v-if="columns.length" v-model="form.toNameField">
              <option value="">默认用终点值</option>
              <option v-for="c in columns" :key="c" :value="c">{{ c }}</option>
            </select>
            <input v-else v-model="form.toNameField" type="text" placeholder="dst_name" />
          </label>
        </div>
      </details>
      <p v-if="!columns.length" class="hint">
        未取到字段列表（接口无样本或库表未选）：可手动填写字段名，保存前仍会校验。
      </p>
    </section>

    <section v-else class="pane">
      <template v-if="preview">
        <div class="summary">
          <span>读取 {{ preview.summary.rowsRead }} 行</span>
          <span>节点 {{ preview.summary.assetCount }}</span>
          <span>关系 {{ preview.summary.relationCount }}</span>
          <span>复用资产 {{ preview.summary.matchedCount }}</span>
          <span>新建资产 {{ preview.summary.newCount }}</span>
          <span>跳过 {{ preview.summary.skippedRows }}</span>
          <StatusTag :tone="preview.readyToBuild ? 'ok' : 'critical'"
                     :text="preview.readyToBuild ? '可构建' : '需要修正'" />
        </div>
        <div v-if="preview.issues.length" class="issues">
          <h4>需要关注</h4>
          <ul>
            <li v-for="(it, i) in preview.issues.slice(0, 8)" :key="i">
              <code>{{ it.code }}</code> {{ it.path }} — {{ it.message }}
            </li>
          </ul>
        </div>
        <GraphEchart :nodes="previewNodes" :links="previewLinks" :height="380" />
        <h4 class="sub">关系预览（前 8 条）</h4>
        <table class="mini">
          <thead><tr><th>关系</th><th>起点</th><th>终点</th><th>环境</th></tr></thead>
          <tbody>
            <tr v-for="(rel, i) in preview.relations.slice(0, 8)" :key="i">
              <td>{{ labelOf(RELATION_TYPE_LABELS, rel.type) }}</td>
              <td class="mono">{{ rel.from }}</td>
              <td class="mono">{{ rel.to }}</td>
              <td>{{ rel.environment }}</td>
            </tr>
          </tbody>
        </table>
        <label class="check publish">
          <input v-model="form.publish" type="checkbox" />
          <span>构建完成后立即发布（替换当前活动版本，旧版本保留可回切）</span>
        </label>
      </template>
      <p v-else class="hint">先在上一步点击“预览”生成关系。</p>
    </section>

    <p v-if="error" class="err" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice">{{ notice }}</p>

    <template #footer>
      <div class="footer">
        <BaseButton :disabled="busy" @click="open = false">取消</BaseButton>
        <div class="right">
          <BaseButton v-if="step > 1" :disabled="busy" @click="step -= 1">上一步</BaseButton>
          <BaseButton v-if="step === 1" type="primary" :disabled="!canNext" @click="step = 2">下一步</BaseButton>
          <BaseButton v-else-if="step === 2" type="primary" :loading="previewing" :disabled="!canNext" @click="runPreview">预览</BaseButton>
          <BaseButton v-else type="primary" :loading="busy" :disabled="!preview?.readyToBuild" @click="saveAndBuild">
            {{ props.editing ? '保存并重新构建' : '保存并构建' }}
          </BaseButton>
        </div>
      </div>
    </template>
  </BaseModal>
</template>

<style scoped>
.steps {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
  margin: 0 0 14px;
}
.steps button {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 52px;
  padding: 0 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel-2);
  color: var(--txt-2);
  text-align: left;
  cursor: pointer;
}
.steps button.done { border-color: var(--acc); }
.steps button.active { border-color: var(--acc); color: var(--txt); }
.steps button span {
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: var(--line);
  color: var(--txt);
  font-size: 12px;
}
.steps button.active span { background: var(--acc); color: var(--bg); }
.steps button b { display: block; font-size: 13px; font-weight: 600; }
.steps button small { display: block; font-size: 11px; color: var(--txt-dim); }
.pane { min-height: 240px; }
.grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.field { display: flex; flex-direction: column; gap: 6px; font-size: 12px; color: var(--txt-dim); }
.field select, .field input {
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel-2);
  color: var(--txt);
  font-size: 13px;
}
.field select:disabled { color: var(--txt-dim); }
.check {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  font-size: 12px;
  color: var(--txt-2);
}
.check.publish { margin-top: 16px; color: var(--txt); }
.advanced { margin-top: 12px; font-size: 12px; color: var(--txt-dim); }
.advanced summary { cursor: pointer; margin-bottom: 10px; }
.hint { margin: 12px 0 0; font-size: 12px; line-height: 1.6; color: var(--txt-dim); }
.err { margin: 12px 0 0; color: var(--sev); font-size: 12px; }
.notice { margin: 12px 0 0; color: var(--ok, #5ad19a); font-size: 12px; }
.summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel-2);
  font-size: 12px;
  color: var(--txt-2);
}
.issues { margin-top: 12px; font-size: 12px; color: var(--txt-dim); }
.issues h4 { margin: 0 0 6px; color: var(--txt); font-size: 12px; }
.issues ul { margin: 0; padding-left: 18px; line-height: 1.7; }
.sub { margin: 16px 0 8px; font-size: 12px; color: var(--txt-dim); }
.mini { width: 100%; border-collapse: collapse; font-size: 12px; }
.mini th, .mini td { padding: 6px 8px; border-bottom: 1px solid var(--line); text-align: left; }
.mini th { color: var(--txt-dim); font-weight: 500; }
.mono { font-family: var(--font-mono, ui-monospace, monospace); }
.footer { display: flex; align-items: center; justify-content: space-between; width: 100%; }
.footer .right { display: flex; gap: 8px; }
</style>
