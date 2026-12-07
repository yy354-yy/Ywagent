<script setup lang="ts">
/* 资产管理（M1-AS-01 + M4-27）：资产台账 / 人工修正 / 映射解析 / 待人工绑定。
 * 后端：core/api/v1/assets.py（GET/POST/PATCH /assets、POST /assets/resolve、
 * GET /asset-match-pending、POST /asset-match-pending/{id}/bind）。
 * 资产主要由探针、数据源、CMDB 导入自动登记；页面只做纠错与映射。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import {
  ASSET_ORIGIN_LABELS,
  assetOriginLabel,
  assetTypeLabel,
  COMMON_STATUS_LABELS,
  labelOf,
} from '@/utils/labels'
import {
  bindAssetPending,
  createAsset,
  fetchAssetPending,
  fetchAssets,
  resolveAsset,
  updateAsset,
} from '@/api/endpoints'
import type { AssetDto, AssetMatchPendingDto, AssetType } from '@/api/types'

const ASSET_TYPES: AssetType[] = [
  'BusinessSystem',
  'Application',
  'Service',
  'Host',
  'DatabaseInstance',
  'Middleware',
]

const message = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)

/* ---------- 资产台账 ---------- */
const assets = ref<AssetDto[]>([])
const assetsLoading = ref(false)
const assetsError = ref('')
const assetKeyword = ref('')
const assetOrigin = ref('')

const assetColumns: TableColumn[] = [
  { key: 'name', title: '资产', width: '240px' },
  { key: 'assetType', title: '类型', width: '110px' },
  { key: 'origin', title: '来源', width: '110px' },
  { key: 'environment', title: '环境', width: '110px', mono: true },
  { key: 'lastSeenAt', title: '最近发现', width: '170px', mono: true },
  { key: 'status', title: '状态', width: '90px' },
  { key: 'actions', title: '操作', width: '90px' },
]

async function loadAssets(): Promise<void> {
  assetsLoading.value = true
  assetsError.value = ''
  try {
    const res = await fetchAssets({
      page: 1,
      pageSize: 200,
      keyword: assetKeyword.value.trim(),
      origin: assetOrigin.value || undefined,
    })
    assets.value = res.items
  } catch (e) {
    assetsError.value = message(e, '资产列表加载失败')
  } finally {
    assetsLoading.value = false
  }
}

/** 采集属性摘要：优先展示 IP/端口/库名/架构，没有则退回外部键。 */
function attrSummary(a: AssetDto): string {
  const attrs = a.attrs || {}
  const parts: string[] = []
  const host = attrs.ip || attrs.host
  if (host) parts.push(String(host))
  if (attrs.port) parts.push(`:${attrs.port}`)
  if (attrs.database) parts.push(`/${attrs.database}`)
  if (attrs.arch) parts.push(String(attrs.arch))
  if (attrs.probeId) parts.push(`探针#${attrs.probeId}`)
  return parts.join(' ') || a.externalKey
}

/* ---------- 人工修正 ---------- */
const FIELD_LABELS: Record<string, string> = {
  name: '名称',
  asset_type: '类型',
  assetType: '类型',
  environment: '环境',
  business: '业务',
  managed_by: '负责人',
  managedBy: '负责人',
  located_in: '位置',
  locatedIn: '位置',
  status: '状态',
}

function lockedLabel(fields: string[] | undefined): string {
  return (fields || []).map((f) => FIELD_LABELS[f] || f).join('、')
}

const editOpen = ref(false)
const editTarget = ref<AssetDto | null>(null)
const editBusy = ref(false)
const editError = ref('')
const editForm = reactive({
  name: '',
  assetType: 'Host' as AssetType,
  environment: 'default',
  business: '',
  managedBy: '',
  locatedIn: '',
  status: 'ACTIVE',
  unlock: false,
})

function openEdit(row: AssetDto): void {
  editTarget.value = row
  editForm.name = row.name
  editForm.assetType = row.assetType as AssetType
  editForm.environment = row.environment
  editForm.business = row.business || ''
  editForm.managedBy = row.managedBy || ''
  editForm.locatedIn = row.locatedIn || ''
  editForm.status = row.status
  editForm.unlock = false
  editError.value = ''
  editOpen.value = true
}

async function submitEdit(): Promise<void> {
  editError.value = ''
  if (!editTarget.value) return
  if (!editForm.name.trim()) return void (editError.value = '资产名称不能为空')
  editBusy.value = true
  try {
    await updateAsset(editTarget.value.assetId, {
      name: editForm.name.trim(),
      assetType: editForm.assetType,
      environment: editForm.environment.trim() || 'default',
      business: editForm.business.trim() || null,
      managedBy: editForm.managedBy.trim() || null,
      locatedIn: editForm.locatedIn.trim() || null,
      status: editForm.status,
      unlock: editForm.unlock,
    })
    toast.success(
      editForm.unlock
        ? '已保存并恢复自动同步'
        : '已保存；修改过的字段已锁定，后续自动采集不会覆盖',
    )
    editOpen.value = false
    await loadAssets()
  } catch (e) {
    editError.value = message(e, '保存失败')
  } finally {
    editBusy.value = false
  }
}

/* ---------- 待人工绑定 ---------- */
const pending = ref<AssetMatchPendingDto[]>([])
function pendingLabel(): string {
  return `${pending.value.length} 条待处理`
}
const pendingLoading = ref(false)
const pendingError = ref('')
const toast = useToastStore()

const pendingColumns: TableColumn[] = [
  { key: 'pendingId', title: 'ID', width: '70px', mono: true },
  { key: 'sourceType', title: '来源类型', width: '150px', mono: true },
  { key: 'externalKey', title: '外部键' },
  { key: 'environment', title: '环境', width: '110px', mono: true },
  { key: 'reason', title: '原因', width: '160px' },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'actions', title: '操作', width: '100px' },
]

async function loadPending(): Promise<void> {
  pendingLoading.value = true
  pendingError.value = ''
  try {
    pending.value = await fetchAssetPending()
  } catch (e) {
    pendingError.value = message(e, '待绑定列表加载失败')
  } finally {
    pendingLoading.value = false
  }
}

/* ---------- 登记 ---------- */
const form = reactive({
  assetType: 'Host' as AssetType,
  name: '',
  sourceType: '',
  externalKey: '',
  environment: 'default',
  business: '',
  managedBy: '',
  locatedIn: '',
  aliases: '',
})
const formError = ref('')
const formBusy = ref(false)
const created = ref<AssetDto | null>(null)

function parseAliases(value: string): string[] {
  return value
    .split(/[,，\s]+/)
    .map((x) => x.trim())
    .filter(Boolean)
}

async function submitCreate(): Promise<void> {
  formError.value = ''
  created.value = null
  if (!form.name.trim()) return void (formError.value = '请填写资产名称')
  if (!form.sourceType.trim()) return void (formError.value = '请填写来源类型（如 CMDB / PROBE）')
  if (!form.externalKey.trim()) return void (formError.value = '请填写外部键')
  formBusy.value = true
  try {
    const body = {
      assetType: form.assetType,
      name: form.name.trim(),
      sourceType: form.sourceType.trim(),
      externalKey: form.externalKey.trim(),
      environment: form.environment.trim() || 'default',
      business: form.business.trim() || null,
      managedBy: form.managedBy.trim() || null,
      locatedIn: form.locatedIn.trim() || null,
      aliases: parseAliases(form.aliases),
    }
    created.value = await createAsset(body)
    toast.success(`资产已登记：#${created.value.assetId}（${created.value.publicId}）`)
  } catch (e) {
    formError.value = message(e, '资产登记失败')
  } finally {
    formBusy.value = false
  }
}

/* ---------- 映射解析 ---------- */
const resolveForm = reactive({ sourceType: '', externalKey: '', environment: 'default' })
const resolveError = ref('')
const resolveBusy = ref(false)
const resolveResult = ref<{ assetId: number | null } | null>(null)

async function submitResolve(): Promise<void> {
  resolveError.value = ''
  resolveResult.value = null
  if (!resolveForm.sourceType.trim() || !resolveForm.externalKey.trim()) {
    resolveError.value = '来源类型与外部键均为必填'
    return
  }
  resolveBusy.value = true
  try {
    resolveResult.value = await resolveAsset({
      sourceType: resolveForm.sourceType.trim(),
      externalKey: resolveForm.externalKey.trim(),
      environment: resolveForm.environment.trim() || 'default',
    })
    if (resolveResult.value.assetId === null) {
      toast.success('未唯一命中，已写入待人工绑定队列')
      await loadPending()
    } else {
      toast.success(`唯一命中资产 #${resolveResult.value.assetId}`)
    }
  } catch (e) {
    resolveError.value = message(e, '映射解析失败')
  } finally {
    resolveBusy.value = false
  }
}

/* ---------- 人工绑定 ---------- */
const bindOpen = ref(false)
const bindTarget = ref<AssetMatchPendingDto | null>(null)
const bindAssetId = ref<number | null>(null)
const bindKeyword = ref('')
const bindError = ref('')
const bindBusy = ref(false)
const assetChoices = ref<AssetDto[]>([])
const bindAssetsLoading = ref(false)

const bindOptions = computed(() => {
  const kw = bindKeyword.value.trim().toLowerCase()
  if (!kw) return assetChoices.value
  return assetChoices.value.filter((a) =>
    `${a.name} ${a.publicId} ${a.assetType} ${a.environment}`.toLowerCase().includes(kw),
  )
})

async function loadAssetChoices(): Promise<void> {
  bindAssetsLoading.value = true
  try {
    const res = await fetchAssets({ page: 1, pageSize: 200 })
    assetChoices.value = res.items
  } catch {
    assetChoices.value = []
  } finally {
    bindAssetsLoading.value = false
  }
}

function openBind(row: AssetMatchPendingDto): void {
  bindTarget.value = row
  bindAssetId.value = null
  bindKeyword.value = ''
  bindError.value = ''
  bindOpen.value = true
  void loadAssetChoices()
}

async function submitBind(): Promise<void> {
  bindError.value = ''
  const assetId = bindAssetId.value
  if (!assetId || !Number.isInteger(assetId) || assetId <= 0) {
    bindError.value = '请选择要绑定的资产'
    return
  }
  if (!bindTarget.value) return
  bindBusy.value = true
  try {
    await bindAssetPending(bindTarget.value.pendingId, assetId)
    toast.success(`待处理 #${bindTarget.value.pendingId} 已绑定到资产 #${assetId}`)
    bindOpen.value = false
    await loadPending()
  } catch (e) {
    bindError.value = message(e, '绑定失败')
  } finally {
    bindBusy.value = false
  }
}

onMounted(() => {
  void loadAssets()
  void loadPending()
})
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">通用配置 · 资产管理</p>
        <h1 class="page-title">资产管理</h1>
        <p class="page-desc">资产由探针、数据源、CMDB 导入自动登记；这里用于核对台账、人工纠错和绑定无法自动匹配的键。</p>
      </div>
      <BaseButton @click="loadAssets">刷新台账</BaseButton>
    </header>

    <section class="card">
      <header class="card-head">
        <div>
          <h2>资产台账</h2>
          <p class="hint">
            最近发现时间来自探针心跳/数据源同步；人工修正过的字段会加锁，自动采集不再覆盖。
          </p>
        </div>
        <div class="filters">
          <input
            v-model="assetKeyword"
            class="text-input"
            type="search"
            placeholder="名称 / 编号 / 外部键"
            @keyup.enter="loadAssets"
          />
          <select v-model="assetOrigin" @change="loadAssets">
            <option value="">全部来源</option>
            <option v-for="(label, key) in ASSET_ORIGIN_LABELS" :key="key" :value="key">
              {{ label }}
            </option>
          </select>
          <BaseButton @click="loadAssets">查询</BaseButton>
        </div>
      </header>
      <ErrorState v-if="assetsError" :text="assetsError" @retry="loadAssets" />
      <BaseTable
        v-else
        :columns="assetColumns"
        :rows="assets"
        :loading="assetsLoading"
        row-key="assetId"
      >
        <template #cell-name="{ row }">
          <div class="asset-name">
            <strong>{{ (row as AssetDto).name }}</strong>
            <span class="mono muted">{{ attrSummary(row as AssetDto) }}</span>
          </div>
        </template>
        <template #cell-assetType="{ value }">{{ assetTypeLabel(value) }}</template>
        <template #cell-origin="{ value }">{{ assetOriginLabel(value) }}</template>
        <template #cell-lastSeenAt="{ value }">
          {{ value ? String(value).replace('T', ' ').slice(0, 19) : '尚未上报' }}
        </template>
        <template #cell-status="{ value }">
          <StatusTag
            :tone="value === 'ACTIVE' ? 'ok' : 'neutral'"
            :text="labelOf(COMMON_STATUS_LABELS, value)"
          />
        </template>
        <template #cell-actions="{ row }">
          <BaseButton @click="openEdit(row as AssetDto)">修正</BaseButton>
        </template>
        <template #empty>
          <EmptyState text="暂无资产：等待探针/数据源上报，或在下方手工登记" />
        </template>
      </BaseTable>
    </section>

    <section class="card">
      <header class="card-head">
        <div>
          <h2>待人工绑定</h2>
          <p class="hint">来自告警/CMDB 映射的 MULTI / ZERO 分支；绑定后写入 resolved_asset_id。</p>
        </div>
        <StatusTag tone="warning" :text="pendingLabel()" />
      </header>
      <ErrorState v-if="pendingError" :text="pendingError" @retry="loadPending" />
      <BaseTable
        v-else
        :columns="pendingColumns"
        :rows="pending"
        :loading="pendingLoading"
        row-key="pendingId"
      >
        <template #cell-status="{ value }">
          <StatusTag tone="warning" :text="labelOf(COMMON_STATUS_LABELS, value)" />
        </template>
        <template #cell-actions="{ row }">
          <BaseButton @click="openBind(row as AssetMatchPendingDto)">绑定</BaseButton>
        </template>
        <template #empty><EmptyState text="没有待人工绑定的映射" /></template>
      </BaseTable>
    </section>

    <div class="grid">
      <section class="card">
        <header class="card-head">
          <div>
            <h2>资产登记</h2>
            <p class="hint">唯一键为（来源类型, 外部键, 环境）；同一外部键可挂多个别名用于跨源匹配。</p>
          </div>
        </header>
        <div class="form">
          <label class="field">
            <span>资产类型</span>
            <select v-model="form.assetType">
              <option v-for="t in ASSET_TYPES" :key="t" :value="t">{{ assetTypeLabel(t) }}</option>
            </select>
          </label>
          <BaseInput v-model="form.name" label="名称" placeholder="order-db-01" />
          <div class="row2">
            <BaseInput v-model="form.sourceType" label="来源类型" placeholder="CMDB" />
            <BaseInput v-model="form.externalKey" label="外部键" placeholder="ci-123456" />
          </div>
          <div class="row2">
            <BaseInput v-model="form.environment" label="环境" placeholder="default" />
            <BaseInput v-model="form.business" label="业务（可选）" placeholder="交易域" />
          </div>
          <div class="row2">
            <BaseInput v-model="form.managedBy" label="负责团队（可选）" placeholder="DBA" />
            <BaseInput v-model="form.locatedIn" label="位置（可选）" placeholder="机房 A" />
          </div>
          <BaseInput v-model="form.aliases" label="别名（可选，逗号分隔）" placeholder="order-db, 订单库" />
          <p v-if="formError" class="err" role="alert">{{ formError }}</p>
          <div v-if="created" class="result">
            已登记：#{{ created.assetId }} · {{ created.publicId }} · {{ created.assetType }} ·
            {{ created.name }}（{{ created.environment }}）
          </div>
          <BaseButton type="primary" :loading="formBusy" @click="submitCreate">登记资产</BaseButton>
        </div>
      </section>

      <section class="card">
        <header class="card-head">
          <div>
            <h2>映射解析</h2>
            <p class="hint">告警/工单入库前用同一唯一键查资产；无唯一命中会落待绑定队列，不自动猜。</p>
          </div>
        </header>
        <div class="form">
          <div class="row2">
            <BaseInput v-model="resolveForm.sourceType" label="来源类型" placeholder="CMDB" />
            <BaseInput v-model="resolveForm.externalKey" label="外部键" placeholder="ci-123456" />
          </div>
          <BaseInput v-model="resolveForm.environment" label="环境" placeholder="default" />
          <p v-if="resolveError" class="err" role="alert">{{ resolveError }}</p>
          <div v-if="resolveResult" class="result">
            <template v-if="resolveResult.assetId === null">
              未唯一命中：已进入待人工绑定队列。
            </template>
            <template v-else>唯一命中：资产 #{{ resolveResult.assetId }}</template>
          </div>
          <BaseButton type="primary" :loading="resolveBusy" @click="submitResolve">解析</BaseButton>
        </div>
      </section>
    </div>

    <BaseDrawer v-model:open="bindOpen" title="人工绑定资产" :width="480">
      <div v-if="bindTarget" class="form">
        <div class="summary">
          <span>待处理</span><strong class="mono">#{{ bindTarget.pendingId }}</strong>
          <span>来源</span><strong class="mono">{{ bindTarget.sourceType }}</strong>
          <span>外部键</span><strong class="mono">{{ bindTarget.externalKey }}</strong>
          <span>环境</span><strong class="mono">{{ bindTarget.environment }}</strong>
          <span>原因</span><strong>{{ bindTarget.reason || '—' }}</strong>
        </div>
        <label class="field">
          <span>目标资产</span>
          <input v-model="bindKeyword" class="text-input" type="search" placeholder="按名称/编号/类型搜索" />
          <select v-model="bindAssetId" :disabled="bindAssetsLoading">
            <option :value="null">{{ bindAssetsLoading ? '加载中…' : '请选择资产' }}</option>
            <option v-for="a in bindOptions" :key="a.assetId" :value="a.assetId">
              #{{ a.assetId }} · {{ a.name }}（{{ a.assetType }} · {{ a.environment }}）
            </option>
          </select>
        </label>
        <p v-if="!bindAssetsLoading && !bindOptions.length" class="hint">
          没有可绑定资产：请先在上方「资产登记」创建。
        </p>
        <p class="hint">只接受已存在资产；绑定后该待处理项置 RESOLVED，可用“刷新待绑定”确认。</p>
        <p v-if="bindError" class="err" role="alert">{{ bindError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="bindOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="bindBusy" @click="submitBind">确认绑定</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="editOpen" title="修正资产" :width="520">
      <div v-if="editTarget" class="form">
        <div class="summary">
          <span>资产</span><strong class="mono">#{{ editTarget.assetId }} · {{ editTarget.publicId }}</strong>
          <span>来源</span><strong>{{ assetOriginLabel(editTarget.origin) }} · {{ editTarget.sourceType }}</strong>
          <span>外部键</span><strong class="mono">{{ editTarget.externalKey }}</strong>
          <template v-if="editTarget.lockedFields?.length">
            <span>已锁定</span><strong>{{ lockedLabel(editTarget.lockedFields) }}</strong>
          </template>
        </div>
        <label class="field">
          <span>资产类型</span>
          <select v-model="editForm.assetType">
            <option v-for="t in ASSET_TYPES" :key="t" :value="t">{{ assetTypeLabel(t) }}</option>
          </select>
        </label>
        <BaseInput v-model="editForm.name" label="名称" />
        <div class="row2">
          <BaseInput v-model="editForm.environment" label="环境" placeholder="production" />
          <label class="field">
            <span>状态</span>
            <select v-model="editForm.status">
              <option value="ACTIVE">启用</option>
              <option value="DISABLED">停用</option>
            </select>
          </label>
        </div>
        <div class="row2">
          <BaseInput v-model="editForm.business" label="业务（可选）" placeholder="交易域" />
          <BaseInput v-model="editForm.managedBy" label="负责团队（可选）" placeholder="DBA" />
        </div>
        <BaseInput v-model="editForm.locatedIn" label="位置（可选）" placeholder="机房 A" />
        <label class="check">
          <input v-model="editForm.unlock" type="checkbox" />
          恢复自动同步（清空全部人工锁定）
        </label>
        <p class="hint">
          保存后本次修改的字段会被锁定，探针/数据源后续采集不会覆盖；勾选“恢复自动同步”可解除。
        </p>
        <p v-if="editError" class="err" role="alert">{{ editError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="editOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="editBusy" @click="submitEdit">保存</BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page { width: 100%; display: flex; flex-direction: column; gap: 16px; }
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.card {
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  background:
    linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0) 30%),
    rgba(14, 19, 23, 0.62);
  box-shadow: var(--edge), var(--e1);
  padding: 16px 18px;
  min-width: 0;
  background-clip: padding-box;
}
.card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.card-head h2 { margin: 0 0 4px; font-size: 14px; font-weight: 620; letter-spacing: -0.01em; }
.hint { margin: 0; color: var(--txt-3); font-size: 11.5px; line-height: 1.65; }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.form { display: flex; flex-direction: column; gap: 12px; padding-top: 4px; }
.field { display: flex; flex-direction: column; gap: 6px; color: var(--txt-2); font-size: 11.5px; }
.field select { height: 34px; padding: 0 10px; border: 1px solid var(--line); border-radius: 8px; background: rgba(0, 0, 0, 0.24); color: var(--txt); }
.field .text-input { height: 34px; padding: 0 10px; border: 1px solid var(--line); border-radius: 8px; background: rgba(0, 0, 0, 0.24); color: var(--txt); }
.row2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.err { color: var(--sev); font-size: 12px; margin: 0; }
.result { padding: 10px 12px; border-radius: 9px; background: rgba(255, 255, 255, 0.04); border: 1px solid var(--line); font-size: 12px; color: var(--txt-2); }
.summary { display: flex; align-items: center; gap: 8px 12px; flex-wrap: wrap; padding: 10px 12px; border-radius: 9px; background: rgba(0, 0, 0, 0.22); border: 1px solid var(--line); font-size: 12px; color: var(--txt-3); }
.summary strong { color: var(--txt); font-weight: 500; }
.mono { font-family: var(--font-mono); }
.filters { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.filters .text-input { height: 34px; min-width: 220px; padding: 0 10px; border: 1px solid var(--line); border-radius: 8px; background: rgba(0, 0, 0, 0.24); color: var(--txt); }
.filters select { height: 34px; padding: 0 10px; border: 1px solid var(--line); border-radius: 8px; background: rgba(0, 0, 0, 0.24); color: var(--txt); }
.asset-name { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.asset-name strong { font-weight: 500; }
.asset-name .muted { color: var(--txt-3); font-size: 11px; }
.check { display: flex; align-items: center; gap: 8px; color: var(--txt-2); font-size: 12px; }
@media (max-width: 1100px) { .grid { grid-template-columns: 1fr; } .row2 { grid-template-columns: 1fr; } }
</style>
