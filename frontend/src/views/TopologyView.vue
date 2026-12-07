<script setup lang="ts">
/* M3-03 图谱构建工作台 + M4-21 关系接入：
 * - 关系接入（推荐）：选库表/接口 → 选字段 → 预览 → 构建发布，不用写 YAML；
 * - YAML 五 Tab（高级）：数据预览/资产匹配/关系预览/构建记录/拓扑浏览。
 * 后端：core/api/v1/topology.py + core/modules/topology/{service,relation_sources}.py */
import { computed, onMounted, ref, watch } from 'vue'
import { useToastStore } from '@/stores/toast'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { ASSET_MATCH_ACTION_LABELS, GRAPH_STATUS_LABELS, labelOf } from '@/utils/labels'
import {
  abortGraphBuild,
  buildRelationSource,
  deleteRelationSource,
  fetchDatasources,
  fetchGraphBuilds,
  fetchGraphView,
  fetchRelationSources,
  importTopology,
  previewRelationSource,
  previewTopology,
  publishGraphBuild,
} from '@/api/endpoints'
import type {
  DatasourceDto,
  GraphBuildDto,
  GraphRelationPreviewDto,
  GraphRelationSourceDto,
  GraphViewDto,
  TopologyPreviewDto,
} from '@/api/types'
import { RELATION_SOURCE_STATUS_LABELS } from '@/utils/labels'
import RelationSourceWizard from '@/components/topology/RelationSourceWizard.vue'
import GraphEchart from '@/components/topology/GraphEchart.vue'

type TabKey = 'sources' | 'preview' | 'match' | 'relations' | 'builds' | 'graph'

const toast = useToastStore()

const TABS: Array<{ key: TabKey; label: string; advanced?: boolean }> = [
  { key: 'sources', label: '关系接入' },
  { key: 'preview', label: 'YAML 导入', advanced: true },
  { key: 'match', label: '资产匹配', advanced: true },
  { key: 'relations', label: '关系预览', advanced: true },
  { key: 'builds', label: '构建记录' },
  { key: 'graph', label: '拓扑浏览' },
]
/** 默认只露出「关系接入 / 构建记录 / 拓扑浏览」三步；YAML 相关 Tab 收进高级模式。 */
const showAdvanced = ref(false)
const visibleTabs = computed(() => TABS.filter((t) => showAdvanced.value || !t.advanced))
watch(showAdvanced, (on) => {
  if (!on && ['preview', 'match', 'relations'].includes(activeTab.value)) {
    activeTab.value = 'sources'
  }
})

const STEPS = [
  '创建 BUILDING 构建记录',
  'Neo4j 写入带 build_id 的待发布批次',
  '校验节点/边数量与关系完整性',
  '事务内切换活动版本指针',
  '新查询统一携带活动 build_id',
  '失败/中止：清理批次并登记孤立批次',
  '旧版本按引用检查与保留期清理',
]

const activeTab = ref<TabKey>('sources')
const error = ref('')

const YAML_TMPL = `assets:
  - asset_type: BusinessSystem
    name: 订单系统
    source_type: cmdb
    external_key: biz-order
    environment: production
  - asset_type: Service
    name: order-api
    source_type: cmdb
    external_key: svc-order-api
    environment: production
  - asset_type: DatabaseInstance
    name: order-db
    source_type: cmdb
    external_key: db-order-01
    environment: production
relations:
  - type: CONTAINS
    from: biz-order
    to: svc-order-api
    environment: production
  - type: DEPENDS_ON
    from: svc-order-api
    to: db-order-01
    environment: production
`

const yamlText = ref(YAML_TMPL)
const previewing = ref(false)
const building = ref(false)
const preview = ref<TopologyPreviewDto | null>(null)
const previewError = ref('')

function msg(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

async function runPreview(): Promise<void> {
  previewing.value = true
  previewError.value = ''
  try {
    preview.value = await previewTopology(yamlText.value)
    activeTab.value = 'match'
    toast.success(`预览完成：资产 ${preview.value.summary.assetCount}、关系 ${preview.value.summary.relationCount}`)
  } catch (e) {
    previewError.value = msg(e, '预览失败')
  } finally {
    previewing.value = false
  }
}

async function runBuild(): Promise<void> {
  building.value = true
  previewError.value = ''
  try {
    const built = await importTopology(yamlText.value, false)
    toast.success(`构建 ${built.bizNo ?? built.buildId} 已完成：${built.status}（${built.nodeCount} 节点 / ${built.edgeCount} 边）`)
    await loadBuilds()
    activeTab.value = 'builds'
  } catch (e) {
    previewError.value = msg(e, '构建失败')
  } finally {
    building.value = false
  }
}

/* ---------- 构建记录 ---------- */
const builds = ref<GraphBuildDto[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const statusFilter = ref('')
const actingId = ref<number | null>(null)
const selected = ref<GraphBuildDto | null>(null)

async function loadBuilds(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const res = await fetchGraphBuilds(page.value, pageSize, statusFilter.value || undefined)
    builds.value = res.items
    total.value = res.total
    if (!selected.value && res.items.length) selected.value = res.items[0]
  } catch (e) {
    error.value = msg(e, '构建记录加载失败')
  } finally {
    loading.value = false
  }
}
/* ---------- M4-21 关系接入 ---------- */
const datasources = ref<DatasourceDto[]>([])
const sources = ref<GraphRelationSourceDto[]>([])
const sourcesLoading = ref(false)
const sourcesError = ref('')
const wizardOpen = ref(false)
const wizardEditing = ref<GraphRelationSourceDto | null>(null)
const savedPreview = ref<GraphRelationPreviewDto | null>(null)
const previewTarget = ref<GraphRelationSourceDto | null>(null)
const sourceBusy = ref<number | null>(null)

async function loadDatasources(): Promise<void> {
  try {
    const res = await fetchDatasources(1, 200)
    datasources.value = res.items
  } catch {
    datasources.value = []
  }
}

async function loadSources(): Promise<void> {
  sourcesLoading.value = true
  sourcesError.value = ''
  try {
    sources.value = await fetchRelationSources()
  } catch (e) {
    sourcesError.value = msg(e, '关系接入列表加载失败')
  } finally {
    sourcesLoading.value = false
  }
}

function datasourceName(id: number): string {
  return datasources.value.find((d) => d.datasourceId === id)?.name ?? `#${id}`
}

function mapText(row: GraphRelationSourceDto, key: string): string {
  const value = (row.mappingJson || {})[key]
  return value === null || value === undefined || value === '' ? '—' : String(value)
}

function openSourceCreate(): void {
  wizardEditing.value = null
  wizardOpen.value = true
}

function openSourceEdit(row: GraphRelationSourceDto): void {
  wizardEditing.value = row
  wizardOpen.value = true
}

async function onSourceDone(name: string): Promise<void> {
  toast.success(`关系接入「${name}」已构建`)
  activeTab.value = 'builds'
  await Promise.all([loadSources(), loadBuilds()])
}

async function previewSaved(row: GraphRelationSourceDto): Promise<void> {
  sourceBusy.value = row.relationSourceId
  sourcesError.value = ''
  try {
    savedPreview.value = await previewRelationSource(row.relationSourceId)
    previewTarget.value = row
  } catch (e) {
    sourcesError.value = msg(e, '预览失败，请检查数据源与字段映射')
  } finally {
    sourceBusy.value = null
  }
}

async function buildSaved(row: GraphRelationSourceDto): Promise<void> {
  if (!window.confirm(`按「${row.name}」构建并发布为活动图谱？旧版本会保留，可回切。`)) return
  sourceBusy.value = row.relationSourceId
  sourcesError.value = ''
  try {
    const built = await buildRelationSource(row.relationSourceId, true)
    toast.success(`构建 ${built.bizNo ?? built.buildId} 已发布：${built.nodeCount} 节点 / ${built.edgeCount} 边`)
    await loadBuilds()
    activeTab.value = 'builds'
  } catch (e) {
    // 透出后端 issues 细节（如「没有生成任何关系」），不只给笼统提示
    const detail = (e as { details?: { issues?: unknown[] } })?.details?.issues
    const suffix = Array.isArray(detail) && detail.length
      ? `：${detail.slice(0, 3).map((i) => String((i as { message?: string })?.message ?? '')).join('；')}`
      : ''
    sourcesError.value = msg(e, '构建失败，请先预览确认关系') + suffix
  } finally {
    sourceBusy.value = null
  }
}

async function removeSource(row: GraphRelationSourceDto): Promise<void> {
  if (!window.confirm(`删除关系接入「${row.name}」？只删配置，已发布的图谱不受影响。`)) return
  sourceBusy.value = row.relationSourceId
  try {
    await deleteRelationSource(row.relationSourceId)
    if (savedPreview.value?.relationSourceId === row.relationSourceId) {
      savedPreview.value = null
    }
    await loadSources()
    toast.success('关系接入已删除')
  } catch (e) {
    sourcesError.value = msg(e, '删除失败')
  } finally {
    sourceBusy.value = null
  }
}

onMounted(() => {
  void loadBuilds()
  void loadDatasources()
  void loadSources()
})

async function publish(row: GraphBuildDto): Promise<void> {
  actingId.value = row.buildId
  try {
    await publishGraphBuild(row.buildId, row.revision)
    toast.success(`${row.bizNo ?? row.buildId} 已发布为活动版本`)
    await loadBuilds()
  } catch (e) {
    toast.error(`发布失败：${msg(e, '校验未通过或修订冲突')}`)
  } finally {
    actingId.value = null
  }
}

async function abort(row: GraphBuildDto): Promise<void> {
  if (!window.confirm(`确认中止构建 ${row.bizNo ?? row.buildId}？将清理该批次。`)) return
  actingId.value = row.buildId
  try {
    await abortGraphBuild(row.buildId, row.revision)
    toast.success(`${row.bizNo ?? row.buildId} 已中止`)
    await loadBuilds()
  } catch (e) {
    toast.error(`中止失败：${msg(e, '状态或修订冲突')}`)
  } finally {
    actingId.value = null
  }
}

async function openGraph(row: GraphBuildDto): Promise<void> {
  selected.value = row
  activeTab.value = 'graph'
  await loadGraph(row.buildId)
}

const buildColumns: TableColumn[] = [
  { key: 'bizNo', title: '构建号', width: '180px', mono: true },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'projection', title: '投影', width: '110px' },
  { key: 'nodeCount', title: '节点', width: '60px', mono: true },
  { key: 'edgeCount', title: '边', width: '60px', mono: true },
  { key: 'revision', title: '修订', width: '60px', mono: true },
  { key: 'publishedAt', title: '发布时间', width: '170px', mono: true },
  { key: 'actions', title: '操作', width: '240px' },
]

function fmt(value: string | null): string {
  return value ? value.replace('T', ' ').slice(0, 19) : '—'
}

function tone(value: string): 'ok' | 'warning' | 'neutral' | 'critical' {
  if (value === 'ACTIVE') return 'ok'
  if (value === 'READY') return 'warning'
  if (value === 'FAILED') return 'critical'
  return 'neutral'
}

/* ---------- 拓扑浏览 ---------- */
const graph = ref<GraphViewDto | null>(null)

/* 图谱 ECharts 渲染数据 */
const savedPreviewGraph = computed(() => {
  const pv = savedPreview.value
  if (!pv) return null
  return {
    nodes: pv.assets.map((a) => ({
      id: a.externalKey,
      name: a.name || a.externalKey,
      group: a.assetType,
      badge: a.action === 'NEW' ? '新建' : (a.action === 'REUSE' ? '复用' : undefined),
    })),
    links: pv.relations.map((r) => ({
      source: r.from, target: r.to,
      label: r.type,
    })),
  }
})
const graphViewChart = computed(() => {
  const g = graph.value
  if (!g || !g.nodes.length) return null
  return {
    nodes: g.nodes.map((n) => ({
      id: String(n.assetId),
      name: n.name || n.assetType,
      group: n.assetType,
    })),
    links: g.edges.map((e) => ({
      source: String(e.fromAssetId),
      target: String(e.toAssetId),
      label: e.relType,
    })),
  }
})
const graphLoading = ref(false)
const graphError = ref('')

async function loadGraph(buildId?: number): Promise<void> {
  graphLoading.value = true
  graphError.value = ''
  try {
    graph.value = await fetchGraphView(buildId)
  } catch (e) {
    graphError.value = msg(e, '拓扑加载失败（图库不可达或无活动版本）')
  } finally {
    graphLoading.value = false
  }
}

const graphColumns: TableColumn[] = [
  { key: 'assetId', title: '资产 ID', width: '90px', mono: true },
  { key: 'assetType', title: '类型', width: '150px' },
  { key: 'name', title: '名称', width: '240px' },
  { key: 'environment', title: '环境', width: '110px' },
]

const currentStep = computed(() => {
  const b = selected.value
  if (!b) return 1
  if (b.projection === 'ACTIVE') return 5
  if (b.status === 'FAILED' || b.status === 'ABORTED') return 6
  if (b.projection === 'SUPERSEDED') return 7
  if (b.status === 'READY') return 4
  if (b.status === 'VALIDATING') return 3
  return 2
})
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="图谱构建"
    :total="total"
    :page-size="pageSize"
    :loading="loading"
    @update:page="loadBuilds"
  >
    <template #actions>
      <BaseButton v-if="activeTab === 'sources'" type="primary" @click="openSourceCreate">
        新建关系接入
      </BaseButton>
      <BaseButton v-else type="primary" :loading="building" @click="runBuild">
        构建并进入 READY
      </BaseButton>
    </template>

    <div class="topo">
    <!-- 七步发布流程（仅高级 YAML 模式） -->
    <ol v-if="showAdvanced && activeTab !== 'sources'" class="steps">
      <li v-for="(s, i) in STEPS" :key="s" :class="{ on: currentStep === i + 1, done: currentStep > i + 1 }">
        <span class="idx">{{ i + 1 }}</span><span class="txt">{{ s }}</span>
      </li>
    </ol>

    <div class="tabs">
      <button
        v-for="t in visibleTabs"
        :key="t.key"
        type="button"
        class="tab"
        :class="{ on: activeTab === t.key }"
        @click="activeTab = t.key; t.key === 'graph' && loadGraph(selected?.buildId)"
      >
        {{ t.label }}
      </button>
      <label class="advanced-toggle" title="手工编辑 YAML 仅用于批量导入或调试">
        <input v-model="showAdvanced" type="checkbox" />
        高级模式
      </label>
      <ErrorState v-if="error" :text="error" @retry="loadBuilds" />
    </div>

    <!-- 关系接入（推荐） -->
    <section v-show="activeTab === 'sources'" class="pane">
      <p class="lead">
        从数据库表或接口读取“起点-终点-关系”，自动生成图谱边；不需要写 YAML。
        关系类型限定为依赖 / 调用 / 部署于 / 包含 / 连接，节点复用资产库六类对象。
      </p>
      <div class="actions">
        <BaseButton :loading="sourcesLoading" @click="loadSources">刷新</BaseButton>
        <span class="hint">配置只保存映射，不保存业务数据行；每次构建实时取数（最多 500 行）。</span>
      </div>
      <ErrorState v-if="sourcesError" :text="sourcesError" @retry="loadSources" />
      <BaseTable
        :columns="[
          { key: 'name', title: '名称', width: '200px' },
          { key: 'kind', title: '来源', width: '90px' },
          { key: 'datasourceId', title: '数据源', width: '180px' },
          { key: 'mapping', title: '字段映射', width: '260px', mono: true },
          { key: 'status', title: '状态', width: '90px' },
          { key: 'actions', title: '操作', width: '260px' },
        ]"
        :rows="sources"
        row-key="relationSourceId"
        :loading="sourcesLoading"
      >
        <template #cell-kind="{ value }">
          {{ value === 'TABLE' ? '库表' : value === 'HTTP' ? '接口' : value }}
        </template>
        <template #cell-datasourceId="{ value }">{{ datasourceName(Number(value)) }}</template>
        <template #cell-mapping="{ row }">
          <span class="mono">
            {{ mapText(row as GraphRelationSourceDto, 'fromField') }}
            → {{ mapText(row as GraphRelationSourceDto, 'toField') }}
            · {{ mapText(row as GraphRelationSourceDto, 'type') }}
          </span>
        </template>
        <template #cell-status="{ value }">
          <StatusTag :tone="value === 'ACTIVE' ? 'ok' : 'neutral'"
                     :text="labelOf(RELATION_SOURCE_STATUS_LABELS, value)" />
        </template>
        <template #cell-actions="{ row }">
          <div class="row-actions">
            <BaseButton :loading="sourceBusy === (row as GraphRelationSourceDto).relationSourceId"
                        @click="previewSaved(row as GraphRelationSourceDto)">预览</BaseButton>
            <BaseButton type="primary"
                        :loading="sourceBusy === (row as GraphRelationSourceDto).relationSourceId"
                        @click="buildSaved(row as GraphRelationSourceDto)">构建并发布</BaseButton>
            <BaseButton @click="openSourceEdit(row as GraphRelationSourceDto)">编辑</BaseButton>
            <BaseButton type="danger"
                        :loading="sourceBusy === (row as GraphRelationSourceDto).relationSourceId"
                        @click="removeSource(row as GraphRelationSourceDto)">删除</BaseButton>
          </div>
        </template>
        <template #empty>
          <EmptyState text="还没有关系接入，点右上角「新建关系接入」从库表或接口生成" />
        </template>
      </BaseTable>

      <div v-if="savedPreview" class="saved-preview">
        <div class="summary">
          <b>{{ previewTarget?.name }}</b>
          <span>读取 {{ savedPreview.summary.rowsRead }} 行</span>
          <span>节点 {{ savedPreview.summary.assetCount }}</span>
          <span>关系 {{ savedPreview.summary.relationCount }}</span>
          <span>跳过 {{ savedPreview.summary.skippedRows }}</span>
          <StatusTag :tone="savedPreview.readyToBuild ? 'ok' : 'critical'"
                     :text="savedPreview.readyToBuild ? '可构建' : '需要修正'" />
          <BaseButton @click="savedPreview = null">收起</BaseButton>
        </div>
        <GraphEchart
          v-if="savedPreviewGraph"
          :nodes="savedPreviewGraph.nodes"
          :links="savedPreviewGraph.links"
          :height="360"
        />
        <div v-if="savedPreview.issues.length" class="issues">
          <ul>
            <li v-for="(it, i) in savedPreview.issues.slice(0, 8)" :key="i">
              <code>{{ it.code }}</code> {{ it.path }} — {{ it.message }}
            </li>
          </ul>
        </div>
        <BaseTable
          v-if="savedPreview.relations.length"
          :columns="[
            { key: 'type', title: '关系', width: '140px' },
            { key: 'from', title: '起点', width: '240px', mono: true },
            { key: 'to', title: '终点', width: '240px', mono: true },
            { key: 'environment', title: '环境', width: '120px' },
          ]"
          :rows="savedPreview.relations.slice(0, 20)"
          row-key="from"
        />
      </div>
    </section>

    <!-- 数据预览 -->
    <section v-show="activeTab === 'preview'" class="pane">
      <textarea v-model="yamlText" class="editor" rows="18" spellcheck="false" />
      <div class="actions">
        <BaseButton type="primary" :loading="previewing" @click="runPreview">解析预览</BaseButton>
        <BaseButton :loading="building" @click="runBuild">构建（不发布）</BaseButton>
        <span class="hint">预览只读：不建构建记录、不写 Neo4j；构建后进入 READY，发布需显式授权。</span>
      </div>
      <p v-if="previewError" class="err" role="alert">{{ previewError }}</p>
      <div v-if="preview" class="summary">
        <span>资产 {{ preview.summary.assetCount }}</span>
        <span>关系 {{ preview.summary.relationCount }}</span>
        <span>复用 {{ preview.summary.matchedCount }}</span>
        <span>新建 {{ preview.summary.newCount }}</span>
        <span>问题 {{ preview.summary.issueCount }}</span>
        <StatusTag :tone="preview.readyToBuild ? 'ok' : 'critical'" :text="preview.readyToBuild ? '可构建' : '存在问题'" />
      </div>
    </section>

    <!-- 资产匹配 -->
    <section v-show="activeTab === 'match'" class="pane">
      <EmptyState v-if="!preview" text="先在「数据预览」解析 YAML" />
      <BaseTable
        v-else
        :columns="[
          { key: 'action', title: '动作', width: '90px' },
          { key: 'externalKey', title: '外部唯一键', width: '220px', mono: true },
          { key: 'assetType', title: '类型', width: '150px' },
          { key: 'name', title: '名称', width: '200px' },
          { key: 'environment', title: '环境', width: '110px' },
          { key: 'assetId', title: '匹配 asset_id', width: '130px', mono: true },
        ]"
        :rows="preview.assets"
        row-key="externalKey"
      >
        <template #cell-action="{ value }">
          <StatusTag :tone="value === 'REUSE' ? 'ok' : 'warning'" :text="labelOf(ASSET_MATCH_ACTION_LABELS, value)" />
        </template>
      </BaseTable>
      <div v-if="preview?.issues.length" class="issues">
        <h4>校验问题</h4>
        <ul>
          <li v-for="(it, i) in preview.issues" :key="i">
            <code>{{ it.code }}</code><span class="mono">{{ it.path }}</span> — {{ it.message }}
          </li>
        </ul>
      </div>
    </section>

    <!-- 关系预览 -->
    <section v-show="activeTab === 'relations'" class="pane">
      <EmptyState v-if="!preview" text="先在「数据预览」解析 YAML" />
      <BaseTable
        v-else
        :columns="[
          { key: 'type', title: '关系', width: '150px' },
          { key: 'from', title: '起点', width: '220px', mono: true },
          { key: 'to', title: '终点', width: '220px', mono: true },
          { key: 'environment', title: '环境', width: '120px' },
          { key: 'faultPropagate', title: '故障传播', width: '100px' },
          { key: 'valid', title: '校验', width: '90px' },
        ]"
        :rows="preview.relations"
        row-key="from"
      >
        <template #cell-valid="{ value }">
          <StatusTag :tone="value ? 'ok' : 'critical'" :text="value ? '通过' : '失败'" />
        </template>
        <template #cell-faultPropagate="{ value }">{{ value ? '是' : '否' }}</template>
      </BaseTable>
    </section>

    <!-- 构建记录 -->
    <section v-show="activeTab === 'builds'" class="pane">
      <div class="actions">
        <label class="filter">
          <span class="label">状态</span>
          <select v-model="statusFilter" @change="page = 1; loadBuilds()">
            <option value="">全部</option>
            <option value="BUILDING">构建中</option>
            <option value="READY">就绪</option>
            <option value="FAILED">失败</option>
            <option value="ABORTED">已中止</option>
            <option value="PURGED">已清理</option>
          </select>
        </label>
        <BaseButton @click="loadBuilds">刷新</BaseButton>
      </div>
      <BaseTable :columns="buildColumns" :rows="builds" row-key="buildId" :loading="loading">
        <template #cell-status="{ value }">
          <StatusTag :tone="tone(String(value))" :text="labelOf(GRAPH_STATUS_LABELS, value)" />
        </template>
        <template #cell-projection="{ value }">
          <StatusTag :tone="tone(String(value))" :text="labelOf(GRAPH_STATUS_LABELS, value)" />
        </template>
        <template #cell-publishedAt="{ value }">
          <span class="mono">{{ fmt(value as string | null) }}</span>
        </template>
        <template #cell-actions="{ row }">
          <div class="row-actions">
            <BaseButton @click="openGraph(row as GraphBuildDto)">浏览</BaseButton>
            <BaseButton
              v-if="(row as GraphBuildDto).status === 'READY' && (row as GraphBuildDto).projection !== 'ACTIVE'"
              type="primary"
              :loading="actingId === (row as GraphBuildDto).buildId"
              @click="publish(row as GraphBuildDto)"
            >
              发布
            </BaseButton>
            <BaseButton
              v-if="['READY', 'BUILDING'].includes((row as GraphBuildDto).status)"
              type="danger"
              :loading="actingId === (row as GraphBuildDto).buildId"
              @click="abort(row as GraphBuildDto)"
            >
              中止
            </BaseButton>
          </div>
        </template>
        <template #empty>
          <EmptyState text="暂无构建记录" />
        </template>
      </BaseTable>
    </section>

    <!-- 拓扑浏览 -->
    <section v-show="activeTab === 'graph'" class="pane">
      <div class="actions">
        <label class="filter">
          <span class="label">构建</span>
          <select
            :value="graph?.buildId ?? ''"
            @change="loadGraph(Number(($event.target as HTMLSelectElement).value) || undefined)"
          >
            <option value="">活动版本</option>
            <option v-for="b in builds" :key="b.buildId" :value="b.buildId">
              {{ b.bizNo ?? b.buildId }} · {{ b.projection }}
            </option>
          </select>
        </label>
        <BaseButton :loading="graphLoading" @click="loadGraph(selected?.buildId)">加载拓扑</BaseButton>
        <span v-if="graph" class="hint">
          build_id={{ graph.buildId ?? '—' }} · {{ graph.nodeCount }} 节点 / {{ graph.edgeCount }} 边
          <em v-if="graph.truncated">（已截断，上限 500）</em>
        </span>
      </div>
      <ErrorState v-if="graphError" :text="graphError" @retry="loadGraph(selected?.buildId)" />
      <template v-else-if="graph">
        <GraphEchart
          v-if="graphViewChart && graphViewChart.nodes.length"
          :nodes="graphViewChart.nodes"
          :links="graphViewChart.links"
          :height="460"
        />
        <h4 class="sub">节点（{{ graph.nodes.length }}）</h4>
        <BaseTable :columns="graphColumns" :rows="graph.nodes" row-key="assetId" :loading="graphLoading">
          <template #empty>
            <EmptyState text="该版本没有节点（图库不可达或批次已清理）" />
          </template>
        </BaseTable>
        <h4 class="sub">关系（{{ graph.edges.length }}）</h4>
        <BaseTable
          :columns="[
            { key: 'fromAssetId', title: '起点 asset_id', width: '140px', mono: true },
            { key: 'toAssetId', title: '终点 asset_id', width: '140px', mono: true },
            { key: 'relType', title: '关系', width: '160px' },
            { key: 'faultPropagate', title: '故障传播', width: '100px' },
          ]"
          :rows="graph.edges"
          row-key="fromAssetId"
        >
          <template #cell-faultPropagate="{ value }">{{ value ? '是' : '否' }}</template>
        </BaseTable>
      </template>
    </section>

    <RelationSourceWizard
      v-model:open="wizardOpen"
      :datasources="datasources"
      :editing="wizardEditing"
      @done="onSourceDone"
    />
    </div>
  </ListPageTemplate>
</template>

<style scoped>
.topo {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 0 16px 24px;
}
.steps {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 6px;
  list-style: none;
  margin: 0;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel);
}
.steps li {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  font-size: 12px;
  color: var(--txt-3);
  padding: 6px 8px;
  border-radius: 6px;
}
.steps li.on {
  background: var(--acc-12);
  color: var(--txt);
}
.steps li.done {
  color: var(--txt-2);
}
.steps .idx {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  border: 1px solid var(--line);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font: 11px var(--font-mono);
}
.tabs {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.tab {
  height: 30px;
  padding: 0 12px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--txt-2);
  font-size: 12.5px;
  cursor: pointer;
}
.tab.on {
  background: var(--acc-12);
  color: var(--txt);
  border-color: var(--line-hi);
}
.advanced-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: auto;
  color: var(--txt-3);
  font-size: 12px;
  cursor: pointer;
  user-select: none;
}
.advanced-toggle input {
  accent-color: var(--acc);
}
.pane {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.editor {
  width: 100%;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel-2);
  color: var(--txt);
  font: 12px/1.55 var(--font-mono);
  resize: vertical;
}
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.filter {
  display: flex;
  align-items: center;
  gap: 4px;
}
.label {
  font-size: 12px;
  color: var(--txt-2);
}
.filter select {
  padding: 5px 8px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
}
.hint {
  font-size: 12px;
  color: var(--txt-3);
}
.err {
  font-size: 12px;
  color: var(--sev);
}
.summary {
  display: flex;
  align-items: center;
  gap: 14px;
  font-size: 12.5px;
  color: var(--txt-2);
  flex-wrap: wrap;
}
.issues {
  border: 1px solid var(--sev);
  border-radius: 8px;
  padding: 10px;
  font-size: 12px;
  color: var(--txt-2);
}
.issues ul {
  margin: 6px 0 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.issues code {
  font-family: var(--font-mono);
  margin-right: 6px;
  color: var(--txt);
}
.lead {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel);
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--txt-2);
}
.saved-preview {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel-2);
}
.saved-preview .issues {
  padding: 8px 10px;
}
.row-actions {
  display: flex;
  gap: 6px;
  flex-wrap: nowrap;
}
.sub {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--txt);
}
</style>
