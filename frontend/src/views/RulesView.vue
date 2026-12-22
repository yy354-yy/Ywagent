<script setup lang="ts">
/* M3-02 规则工作台：版本列表 / 草稿构建（宽松校验 issues）/ 发布·停用·启用（CAS）/ 回放
 * 后端：core/api/v1/rules.py + core/modules/rule_mgmt/service.py
 * 规则 body 使用 raw 响应，保持 event_type 等 snake_case 键不被映射改写。 */
import { onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { ISSUE_SEVERITY_LABELS, RULE_STATUS_LABELS, RULE_VERDICT_LABELS, VERDICT_STATUS_LABELS, labelOf } from '@/utils/labels'
import {
  deleteRuleVersion,
  fetchRuleDslSchema,
  fetchRuleVersion,
  fetchRules,
  importRuleYaml,
  publishRule,
  replayRule,
  saveRuleDraft,
  setRuleEnabled,
  updateRuleDraft,
} from '@/api/endpoints'
import type {
  RuleDslConditionKindDto,
  RuleDslFieldDto,
  RuleDslSchemaDto,
  RuleReplayDto,
  RuleValidationIssueDto,
  RuleVersionDetailDto,
  RuleVersionRowDto,
} from '@/api/types'

import { useActionConfirm } from '@/composables/useActionConfirm'

const ask = useActionConfirm()

const toast = useToastStore()

/** 规则动作类型中文名（提交仍用英文 code） */
const ACTION_TYPE_TEXT: Record<string, string> = {
  notify: '发送通知',
  analysis_task: '生成分析任务',
  attach_evidence: '附加证据',
  create_ticket: '建单（已下线）',
}

const items = ref<RuleVersionRowDto[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 10
const loading = ref(false)
const error = ref('')
const filterCode = ref('')
const filterStatus = ref('')
const actingId = ref<number | null>(null)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const res = await fetchRules({
      page: page.value,
      pageSize,
      code: filterCode.value.trim() || undefined,
      status: filterStatus.value || undefined,
    })
    items.value = res.items
    total.value = res.total
  } catch (e) {
    error.value = message(e, '规则列表加载失败')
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

function tone(status: string): 'ok' | 'warning' | 'neutral' | 'critical' {
  if (status === 'PUBLISHED') return 'ok'
  if (status === 'DRAFT') return 'warning'
  if (status === 'DISABLED') return 'neutral'
  return 'critical'
}

const columns: TableColumn[] = [
  { key: 'code', title: '规则编码', width: '220px' },
  { key: 'version', title: '版本', width: '60px', mono: true },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'priority', title: '优先级', width: '70px', mono: true },
  { key: 'revision', title: '修订', width: '60px', mono: true },
  { key: 'published_at', title: '发布时间', width: '170px', mono: true },
  { key: 'actions', title: '操作', width: '390px' },
]

/* ---------- 新建 / 编辑草稿 ---------- */
const draftOpen = ref(false)
const draftTarget = ref<RuleVersionDetailDto | null>(null)
const draftMode = ref<'VISUAL' | 'YAML' | 'JSON'>('YAML')
const draftText = ref('')
const draftError = ref('')
const draftSaving = ref(false)
const issues = ref<RuleValidationIssueDto[]>([])
const revision = ref<number | null>(null)

const TEMPLATE = `code: RULE_DEMO_001
version: 1
enabled: true
scope:
  environment: production
trigger:
  event_type: db_connection_usage_high
conditions:
  all:
    - metric: db.connection.usage
      operator: gte
      value: 90
      duration_s: 300
      min_coverage_ratio: 0.8
      max_sample_gap_s: 90
conclusion:
  code: db_connection_exhaustion
  severity: high
evidence:
  required:
    - anchor_alert
    - symptom_alert
`

/* ---------- M4-15 可视化字段目录（后端 DSL 派生） ---------- */
const dsl = ref<RuleDslSchemaDto | null>(null)
const visualSupported = ref(true)
const visual = reactive<{
  body: Record<string, any>
  combinator: 'all' | 'any'
  rows: Array<{ kind: string; values: Record<string, any> }>
}>({ body: {}, combinator: 'all', rows: [] })

async function ensureDsl(): Promise<boolean> {
  if (dsl.value) return true
  try {
    dsl.value = await fetchRuleDslSchema()
    return true
  } catch (e) {
    draftError.value = message(e, '规则字段目录加载失败')
    return false
  }
}

function deepClone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}

function getPath(obj: Record<string, any>, path: string): any {
  return path.split('.').reduce<any>(
    (acc, key) => (acc == null ? undefined : acc[key]), obj)
}

function setPath(obj: Record<string, any>, path: string, value: any): void {
  const keys = path.split('.')
  let cur = obj
  for (const key of keys.slice(0, -1)) {
    if (!cur[key] || typeof cur[key] !== 'object') cur[key] = {}
    cur = cur[key]
  }
  cur[keys[keys.length - 1]] = value
}

function fieldPath(section: string, key: string): string {
  if (section === 'basic') return key
  if (section === 'exclusions') return 'exclusions'
  return `${section}.${key}`
}

function kindSpec(kind: string): RuleDslConditionKindDto | undefined {
  return dsl.value?.condition_kinds.find((item) => item.kind === kind)
}

function rowField(kind: string, key: string): RuleDslFieldDto | undefined {
  return kindSpec(kind)?.fields.find((f) => f.key === key)
}

function defaultsFor(kind: string): Record<string, any> {
  const values: Record<string, any> = {}
  for (const f of kindSpec(kind)?.fields ?? []) {
    if (f.key === 'operator') values.operator = f.options?.[0] ?? ''
    else if (f.type === 'integer' || f.type === 'number') {
      values[f.key] = f.key === 'min_count' ? 1 : 0
    } else values[f.key] = ''
  }
  return values
}

function resetVisual(source?: Record<string, any>): boolean {
  visualSupported.value = true
  const draft = deepClone(source ?? dsl.value?.default_draft ?? {})
  visual.body = draft
  visual.rows = []
  const condition = draft.conditions as Record<string, any> | undefined
  if (condition == null) {
    visual.combinator = 'all'
    return true
  }
  const keys = ['all', 'any'].filter((k) => k in condition)
  if (keys.length !== 1 || !Array.isArray(condition[keys[0]])) {
    visualSupported.value = false
    return false
  }
  visual.combinator = keys[0] as 'all' | 'any'
  for (const leaf of condition[visual.combinator] as Array<Record<string, any>>) {
    const kind = ['metric', 'alert_type', 'asset_attr'].find((k) => k in leaf)
    if (!kind || 'all' in leaf || 'any' in leaf || 'not' in leaf) {
      visualSupported.value = false
      return false
    }
    const values: Record<string, any> = { ...leaf }
    if (Array.isArray(values.value)) {
      if (values.operator === 'between') {
        values.value_lo = values.value[0]
        values.value_hi = values.value[1]
      } else {
        values.value = values.value.join(', ')
      }
    }
    visual.rows.push({ kind, values })
  }
  return true
}

function rowFieldVisible(kind: string, key: string, values: Record<string, any>): boolean {
  if (kind === 'asset_attr' && key === 'value' && values.operator === 'exists') return false
  return true
}

function buildLeaf(row: { kind: string; values: Record<string, any> }): Record<string, any> {
  const leaf: Record<string, any> = {}
  for (const f of kindSpec(row.kind)?.fields ?? []) {
    if (!rowFieldVisible(row.kind, f.key, row.values)) continue
    const value = row.values[f.key]
    if (value === '' || value == null) continue
    if (f.key === 'value') {
      if (row.kind === 'asset_attr' && ['in', 'not_in'].includes(String(row.values.operator))) {
        leaf.value = String(value).split(',').map((s) => s.trim()).filter(Boolean)
      } else if (row.kind === 'asset_attr') {
        leaf.value = value
      } else if (row.values.operator === 'between') {
        leaf.value = [Number(row.values.value_lo ?? 0), Number(row.values.value_hi ?? 0)]
      } else {
        leaf.value = Number(value)
      }
    } else if (f.type === 'integer' || f.type === 'number') {
      leaf[f.key] = Number(value)
    } else {
      leaf[f.key] = value
    }
  }
  return leaf
}

function buildBody(): Record<string, any> {
  const body = deepClone(visual.body)
  body.conditions = { [visual.combinator]: visual.rows.map(buildLeaf) }
  for (const key of ['scope', 'time', 'topology', 'actions', 'exclusions']) {
    const value = body[key]
    if (value && typeof value === 'object' && !Array.isArray(value)
      && Object.keys(value).length === 0) delete body[key]
    if (Array.isArray(value) && value.length === 0) delete body[key]
  }
  return body
}

function validateVisual(): string {
  for (const section of dsl.value?.sections ?? []) {
    if (section.section === 'actions') continue
    for (const f of section.fields) {
      if (!f.required) continue
      const value = getPath(visual.body, fieldPath(section.section, f.key))
      if (value == null || (Array.isArray(value) && value.length === 0)
        || String(value).trim() === '') {
        return `请填写${f.label}`
      }
    }
  }
  if (visual.rows.length < (dsl.value?.limits.condition_min_items ?? 1)) {
    return '至少需要一条条件'
  }
  for (const row of visual.rows) {
    const spec = kindSpec(row.kind)
    for (const f of spec?.fields ?? []) {
      if (!f.required || !rowFieldVisible(row.kind, f.key, row.values)) continue
      if (f.key === 'value' && row.values.operator === 'between') {
        if (row.values.value_lo == null || row.values.value_hi == null
          || String(row.values.value_lo) === '' || String(row.values.value_hi) === '') {
          return `${spec?.label ?? row.kind}：请填写${f.label}上下限`
        }
        continue
      }
      const value = row.values[f.key]
      if (value == null || String(value).trim() === '') {
        return `${spec?.label ?? row.kind}：请填写${f.label}`
      }
    }
  }
  return ''
}

function setMode(mode: 'VISUAL' | 'JSON' | 'YAML'): void {
  if (mode === draftMode.value) return
  if (mode === 'JSON') {
    draftText.value = JSON.stringify(buildBody(), null, 2)
    draftMode.value = 'JSON'
    return
  }
  if (mode === 'VISUAL') {
    try {
      const parsed = JSON.parse(draftText.value) as Record<string, any>
      if (!resetVisual(parsed)) {
        draftError.value = '该规则含嵌套条件组或 not，暂不支持可视化编辑，请继续使用 JSON 高级模式'
        return
      }
      draftMode.value = 'VISUAL'
      draftError.value = ''
    } catch {
      draftError.value = 'JSON 解析失败，无法切回可视化'
    }
    return
  }
  draftMode.value = 'YAML'
}

function addRow(): void {
  const kind = dsl.value?.condition_kinds[0]?.kind ?? 'metric'
  visual.rows.push({ kind, values: defaultsFor(kind) })
}

function changeKind(index: number, kind: string): void {
  visual.rows[index] = { kind, values: defaultsFor(kind) }
}

function removeRow(index: number): void {
  visual.rows.splice(index, 1)
}

function evidenceOptions(
  f: RuleDslFieldDto, section: string,
): Array<{ value: string; implemented: boolean }> {
  const implKey = section === 'evidence'
    ? (f.key === 'required' ? 'evidence_required' : 'evidence_supporting')
    : section === 'exclusions' ? 'exclusions' : ''
  const implemented = implKey
    ? new Set(dsl.value?.implemented[implKey] ?? [])
    : null
  return (f.options ?? []).map((value) => ({
    value,
    implemented: implemented ? implemented.has(value) : true,
  }))
}

function toggleList(path: string, option: string, checked: boolean): void {
  const current = (getPath(visual.body, path) as string[] | undefined) ?? []
  setPath(visual.body, path, checked
    ? [...new Set([...current, option])]
    : current.filter((value) => value !== option))
}

function addAction(): void {
  if (!Array.isArray(visual.body.actions)) visual.body.actions = []
  visual.body.actions.push({ type: 'notify', channels: [] })
}

function removeAction(index: number): void {
  ;(visual.body.actions as Array<Record<string, unknown>>).splice(index, 1)
}

async function openCreate(): Promise<void> {
  draftTarget.value = null
  draftError.value = ''
  issues.value = []
  revision.value = null
  draftOpen.value = true
  if (await ensureDsl()) {
    resetVisual()
    draftMode.value = 'VISUAL'
    draftText.value = ''
  } else {
    draftMode.value = 'YAML'
    draftText.value = TEMPLATE
  }
}

async function openEdit(row: RuleVersionRowDto): Promise<void> {
  draftTarget.value = null
  draftMode.value = 'JSON'
  draftText.value = ''
  draftError.value = ''
  issues.value = []
  revision.value = row.revision
  draftOpen.value = true
  const hasDsl = await ensureDsl()
  try {
    const detail = await fetchRuleVersion(row.rule_version_id)
    draftTarget.value = detail
    revision.value = detail.revision
    if (hasDsl && resetVisual(detail.body)) {
      draftMode.value = 'VISUAL'
    } else {
      draftMode.value = 'JSON'
      draftText.value = JSON.stringify(detail.body, null, 2)
    }
  } catch (e) {
    draftError.value = message(e, '规则版本加载失败')
  }
}

function parseDraft(): Record<string, unknown> | null {
  if (draftMode.value === 'YAML') return null // YAML 走 import-yaml 服务端解析
  try {
    const parsed = JSON.parse(draftText.value) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      draftError.value = '规则体必须是 JSON 对象'
      return null
    }
    return parsed as Record<string, unknown>
  } catch {
    draftError.value = 'JSON 解析失败，请检查语法'
    return null
  }
}

async function saveDraft(): Promise<void> {
  draftError.value = ''
  if (draftMode.value === 'VISUAL') {
    if (!dsl.value) {
      draftError.value = '规则字段目录未加载，无法保存可视化表单'
      return
    }
    const invalid = validateVisual()
    if (invalid) {
      draftError.value = invalid
      return
    }
  }
  draftSaving.value = true
  const immutable = draftTarget.value && draftTarget.value.status !== 'DRAFT'
  try {
    if (draftMode.value === 'YAML') {
      const saved = await importRuleYaml(draftText.value)
      issues.value = saved.validation_issues ?? []
      toast.success(`草稿已保存（v${saved.version}，id=${saved.rule_version_id}）`)
      draftTarget.value = await fetchRuleVersion(saved.rule_version_id)
      revision.value = draftTarget.value.revision
      if (dsl.value && resetVisual(draftTarget.value.body)) {
        draftMode.value = 'VISUAL'
        draftText.value = ''
      } else {
        draftMode.value = 'JSON'
        draftText.value = JSON.stringify(draftTarget.value.body, null, 2)
      }
    } else {
      const body = draftMode.value === 'VISUAL' ? buildBody() : parseDraft()
      if (!body) return
      if (draftTarget.value) {
        if (immutable) {
          draftError.value = '已发布版本不可修改；请基于新草稿修改'
          return
        }
        const saved = await updateRuleDraft(draftTarget.value.rule_version_id, body, revision.value ?? undefined)
        revision.value = saved.revision
        issues.value = []
        toast.success(`草稿已更新（修订 ${saved.revision}）`)
        draftTarget.value = { ...draftTarget.value, body, revision: saved.revision }
      } else {
        const saved = await saveRuleDraft(body)
        issues.value = saved.validation_issues ?? []
        toast.success(`草稿已保存（v${saved.version}，id=${saved.rule_version_id}）`)
        draftTarget.value = await fetchRuleVersion(saved.rule_version_id)
        revision.value = draftTarget.value.revision
        if (dsl.value && resetVisual(draftTarget.value.body)) {
          draftMode.value = 'VISUAL'
          draftText.value = ''
        } else {
          draftMode.value = 'JSON'
          draftText.value = JSON.stringify(draftTarget.value.body, null, 2)
        }
      }
    }
    await load()
  } catch (e) {
    draftError.value = message(e, '草稿保存失败')
  } finally {
    draftSaving.value = false
  }
}

/* ---------- 发布 / 停用 / 启用 ---------- */
async function publish(row: RuleVersionRowDto): Promise<void> {
  actingId.value = row.rule_version_id
  try {
    await publishRule(row.rule_version_id, row.revision)
    toast.success(`已发布 ${row.code} v${row.version}`)
    await load()
  } catch (e) {
    toast.error(`发布失败：${message(e, '校验未通过或修订冲突')}`)
  } finally {
    actingId.value = null
  }
}

async function toggle(row: RuleVersionRowDto, next?: boolean): Promise<void> {
  actingId.value = row.rule_version_id
  try {
    const enabled = next ?? row.status === 'DISABLED'
    await setRuleEnabled(row.rule_version_id, row.revision, enabled)
    toast.success(`${row.code} v${row.version} 已${enabled ? '启用' : '停用'}`)
    await load()
  } catch (e) {
    toast.error(`操作失败：${message(e, '状态冲突，请刷新后重试')}`)
  } finally {
    actingId.value = null
  }
}

/* ---------- 删除 ---------- */
async function remove(row: RuleVersionRowDto): Promise<void> {
  if (row.status === 'PUBLISHED') {
    toast.error('已发布的规则请先停用后再删除')
    return
  }
  if (!(await ask(`删除规则「${row.code} v${row.version}」？`, '已被诊断分析引用时会拒绝删除；最后一个版本删除后规则集一并删除。', '删除规则', true))) {
    return
  }
  actingId.value = row.rule_version_id
  try {
    await deleteRuleVersion(row.rule_version_id, row.revision)
    toast.success(`已删除 ${row.code} v${row.version}`)
    if (items.value.length === 1 && page.value > 1) page.value -= 1
    await load()
  } catch (e) {
    toast.error(`删除失败：${message(e, '存在引用或状态不允许')}`)
  } finally {
    actingId.value = null
  }
}

/* ---------- 回放 ---------- */
const replayOpen = ref(false)
const replayTarget = ref<RuleVersionRowDto | null>(null)
const replayForm = reactive({ start: '', end: '', assetId: '' })
const replayResult = ref<RuleReplayDto | null>(null)
const replayError = ref('')
const replaying = ref(false)
const replayNeedsAsset = ref(false)
const replayMetaLoading = ref(false)

/** 规则是否按单对象取证：metric / asset_attr / 非空 topology 需要具体 asset_id；ALERT 可全量。 */
function ruleNeedsAsset(node: unknown): boolean {
  if (node == null || typeof node !== 'object') return false
  if (Array.isArray(node)) return node.some(ruleNeedsAsset)
  const obj = node as Record<string, unknown>
  const op = String(obj.op ?? '').toUpperCase()
  if (op === 'METRIC' || op === 'ASSET_ATTR') return true
  // 原始 DSL 条件叶子没有 op，只有 metric/asset_attr 键；编译后的树才带 op。
  if (obj.metric != null || obj.asset_attr != null) return true
  const topology = obj.topology
  if (topology != null) {
    if (typeof topology === 'object') {
      if (Object.keys(topology as Record<string, unknown>).length > 0) return true
    } else if (String(topology).trim() !== '') {
      return true
    }
  }
  return Object.entries(obj)
    .filter(([key]) => key !== 'topology')
    .some(([, value]) => ruleNeedsAsset(value))
}

function isoLocal(d: Date): string {
  const pad = (n: number): string => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:00`
}

async function openReplay(row: RuleVersionRowDto): Promise<void> {
  replayTarget.value = row
  const end = new Date()
  const start = new Date(end.getTime() - 60 * 60 * 1000)
  replayForm.start = isoLocal(start)
  replayForm.end = isoLocal(end)
  replayForm.assetId = ''
  replayResult.value = null
  replayError.value = ''
  replayNeedsAsset.value = false
  replayMetaLoading.value = true
  replayOpen.value = true
  try {
    const detail = await fetchRuleVersion(row.rule_version_id)
    replayNeedsAsset.value = ruleNeedsAsset(detail.body)
  } catch {
    replayNeedsAsset.value = false
  } finally {
    replayMetaLoading.value = false
  }
}

async function runReplay(): Promise<void> {
  if (!replayTarget.value || replayMetaLoading.value) return
  if (replayNeedsAsset.value && !replayForm.assetId.trim()) {
    replayError.value = '该规则按对象取证，请填写对象标识（asset_id）'
    return
  }
  replaying.value = true
  replayError.value = ''
  replayResult.value = null
  try {
    const asset = replayForm.assetId.trim() ? Number(replayForm.assetId) : null
    replayResult.value = await replayRule(replayTarget.value.rule_version_id, {
      start: replayForm.start,
      end: replayForm.end,
      asset_id: asset,
    })
  } catch (e) {
    replayError.value = message(e, '回放失败')
  } finally {
    replaying.value = false
  }
}
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="规则工作台"
    :total="total"
    :page-size="pageSize"
    :loading="loading"
    @update:page="load"
  >
    <template #actions>
      <BaseButton type="primary" @click="openCreate">新建规则草稿</BaseButton>
    </template>
    <template #filters>
      <div class="rules-filters">
        <BaseInput v-model="filterCode" label="规则编码" placeholder="精确匹配" />
        <label class="ui-field rules-filter-status">
          <span class="ui-field__label">状态</span>
          <select v-model="filterStatus" class="rules-select">
            <option value="">全部</option>
            <option value="DRAFT">草稿</option>
            <option value="PUBLISHED">已发布</option>
            <option value="DISABLED">已停用</option>
          </select>
        </label>
        <BaseButton class="rules-filter-submit" @click="page = 1; load()">查询</BaseButton>
      </div>
    </template>

    <div class="cross-link">
      需要从「数据库表 / HTTP 接口」生成图谱关系？请到
      <router-link to="/topology">图谱构建 · 关系接入</router-link>
      。这个页面负责告警判定规则（阈值/同比/缺失），不生成资产关系。
    </div>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="items" row-key="rule_version_id" :loading="loading">
      <template #cell-status="{ row }">
        <span class="toggle-cell" :class="{ 'is-off': (row as RuleVersionRowDto).status !== 'PUBLISHED' }">
          <BaseSwitch
            size="sm"
            :model-value="(row as RuleVersionRowDto).status === 'PUBLISHED'"
            :disabled="(row as RuleVersionRowDto).status === 'DRAFT'"
            :loading="actingId === (row as RuleVersionRowDto).rule_version_id"
            :label="`规则 ${(row as RuleVersionRowDto).code} v${(row as RuleVersionRowDto).version} 启用状态`"
            @change="(v: boolean) => toggle(row as RuleVersionRowDto, v)"
          />
          <span>{{ labelOf(RULE_STATUS_LABELS, (row as RuleVersionRowDto).status) }}</span>
        </span>
      </template>
      <template #cell-published_at="{ value }">
        <span class="mono">{{ fmt(value as string | null) }}</span>
      </template>
      <template #cell-actions="{ row }">
        <div class="row-actions">
          <BaseButton @click="openEdit(row as RuleVersionRowDto)">草稿</BaseButton>
          <BaseButton
            v-if="(row as RuleVersionRowDto).status === 'DRAFT'"
            type="primary"
            :loading="actingId === (row as RuleVersionRowDto).rule_version_id"
            @click="publish(row as RuleVersionRowDto)"
          >
            发布
          </BaseButton>
          <BaseButton @click="openReplay(row as RuleVersionRowDto)">回放</BaseButton>
          <BaseButton type="danger" @click="remove(row as RuleVersionRowDto)">删除</BaseButton>
        </div>
      </template>
      <template #empty>
        <EmptyState text="暂无规则版本，点击右上角新建草稿" />
      </template>
    </BaseTable>

    <!-- 草稿构建 -->
    <BaseDrawer
      v-model:open="draftOpen"
      :title="draftTarget ? `规则草稿 · ${draftTarget.code} v${draftTarget.version}` : '新建规则草稿'"
      :width="760"
    >
      <div class="form">
        <div class="mode-switch">
          <BaseButton
            :type="draftMode === 'VISUAL' ? 'primary' : 'ghost'"
            @click="setMode('VISUAL')"
          >
            可视化
          </BaseButton>
          <BaseButton
            :type="draftMode === 'JSON' ? 'primary' : 'ghost'"
            @click="setMode('JSON')"
          >
            JSON 高级
          </BaseButton>
          <BaseButton
            v-if="!draftTarget"
            :type="draftMode === 'YAML' ? 'primary' : 'ghost'"
            @click="setMode('YAML')"
          >
            YAML 导入
          </BaseButton>
          <span v-if="revision != null" class="hint">修订 {{ revision }}</span>
        </div>

        <div v-if="draftMode === 'VISUAL' && dsl" class="visual">
          <section v-for="section in dsl.sections" :key="section.section" class="vsection">
            <h4 class="vtitle">{{ section.title }}</h4>

            <template v-if="section.section === 'actions'">
              <div
                v-for="(action, index) in (visual.body.actions as Array<Record<string, any>> | undefined) ?? []"
                :key="index"
                class="action-row"
              >
                <label class="vfield">
                  <span>动作类型</span>
                  <select v-model="action.type">
                    <option v-for="opt in dsl.implemented.action_type" :key="opt" :value="opt">
                      {{ ACTION_TYPE_TEXT[opt] ?? opt }}
                    </option>
                  </select>
                </label>
                <BaseInput
                  v-if="action.type === 'notify'"
                  :model-value="Array.isArray(action.channels) ? action.channels.join(', ') : ''"
                  label="通知渠道编码（逗号分隔，留空用默认渠道）"
                  placeholder="ops-webhook, oncall-sms"
                  @update:model-value="(v: string) => action.channels = v.split(',').map((s: string) => s.trim()).filter(Boolean)"
                />
                <BaseInput v-model="action.policy" label="动作策略（可选）" />
                <BaseButton type="danger" @click="removeAction(index)">移除</BaseButton>
              </div>
              <BaseButton @click="addAction">添加动作</BaseButton>
            </template>

            <div v-else class="vgrid">
              <template v-for="f in section.fields" :key="f.key">
                <label v-if="f.type === 'boolean'" class="vcheck">
                  <input
                    type="checkbox"
                    :checked="Boolean(getPath(visual.body, fieldPath(section.section, f.key)))"
                    @change="setPath(visual.body, fieldPath(section.section, f.key), ($event.target as HTMLInputElement).checked)"
                  />
                  <span>{{ f.label }}</span>
                </label>
                <label v-else-if="f.type === 'enum'" class="vfield">
                  <span>{{ f.label }}<em v-if="f.required"> *</em></span>
                  <select
                    :value="String(getPath(visual.body, fieldPath(section.section, f.key)) ?? '')"
                    @change="setPath(visual.body, fieldPath(section.section, f.key), ($event.target as HTMLSelectElement).value)"
                  >
                    <option value="">未设置</option>
                    <option v-for="opt in f.options" :key="opt" :value="opt">{{ opt }}</option>
                  </select>
                </label>
                <div v-else-if="f.type === 'string_list'" class="vfield vfull">
                  <span>{{ f.label }}<em v-if="f.required"> *</em></span>
                  <div class="check-grid">
                    <label v-for="opt in evidenceOptions(f, section.section)" :key="opt.value" class="vcheck">
                      <input
                        type="checkbox"
                        :checked="((getPath(visual.body, fieldPath(section.section, f.key)) as string[] | undefined) ?? []).includes(opt.value)"
                        @change="toggleList(fieldPath(section.section, f.key), opt.value, ($event.target as HTMLInputElement).checked)"
                      />
                      <span>
                        {{ opt.value }}
                        <em v-if="!opt.implemented" class="warn">（未实现，不可发布）</em>
                      </span>
                    </label>
                  </div>
                </div>
                <label v-else class="vfield">
                  <span>{{ f.label }}<em v-if="f.required"> *</em></span>
                  <input
                    :type="f.type === 'integer' || f.type === 'number' ? 'number' : 'text'"
                    :value="getPath(visual.body, fieldPath(section.section, f.key)) ?? ''"
                    :min="f.min"
                    :max="f.max"
                    @input="setPath(visual.body, fieldPath(section.section, f.key), f.type === 'integer' || f.type === 'number' ? Number(($event.target as HTMLInputElement).value) : ($event.target as HTMLInputElement).value)"
                  />
                </label>
              </template>
            </div>
          </section>

          <section class="vsection">
            <h4 class="vtitle">
              条件组
              <select v-model="visual.combinator" class="inline-select">
                <option value="all">全部满足 (all)</option>
                <option value="any">任一满足 (any)</option>
              </select>
            </h4>
            <p class="hint">可视化只编辑扁平条件组，嵌套条件请用 JSON 模式。</p>
            <div v-for="(row, index) in visual.rows" :key="index" class="condition-row">
              <label class="vfield">
                <span>条件类型</span>
                <select
                  :value="row.kind"
                  @change="changeKind(index, ($event.target as HTMLSelectElement).value)"
                >
                  <option v-for="kind in dsl.condition_kinds" :key="kind.kind" :value="kind.kind">
                    {{ kind.label }}
                  </option>
                </select>
              </label>
              <template v-for="f in kindSpec(row.kind)?.fields ?? []" :key="f.key">
                <template v-if="rowFieldVisible(row.kind, f.key, row.values)">
                  <label v-if="f.type === 'enum'" class="vfield">
                    <span>{{ f.label }}<em v-if="f.required"> *</em></span>
                    <select v-model="row.values[f.key]">
                      <option v-for="opt in f.options" :key="opt" :value="opt">{{ opt }}</option>
                    </select>
                  </label>
                  <label v-else-if="f.key === 'value' && f.type === 'number_or_range'" class="vfield">
                    <span>{{ f.label }}<em v-if="f.required"> *</em></span>
                    <div v-if="row.values.operator === 'between'" class="range-row">
                      <input v-model.number="row.values.value_lo" type="number" placeholder="下限" />
                      <span>~</span>
                      <input v-model.number="row.values.value_hi" type="number" placeholder="上限" />
                    </div>
                    <input v-else v-model.number="row.values.value" type="number" />
                  </label>
                  <label v-else class="vfield">
                    <span>{{ f.label }}<em v-if="f.required"> *</em></span>
                    <input
                      :type="f.type === 'integer' || f.type === 'number' ? 'number' : 'text'"
                      v-model="row.values[f.key]"
                      :min="f.min"
                      :max="f.max"
                      :placeholder="row.kind === 'asset_attr' && ['in','not_in'].includes(String(row.values.operator)) ? '多个值用逗号分隔' : ''"
                    />
                  </label>
                </template>
              </template>
              <BaseButton type="danger" @click="removeRow(index)">删除</BaseButton>
            </div>
            <BaseButton @click="addRow">添加条件</BaseButton>
          </section>
        </div>
        <textarea v-else v-model="draftText" class="editor" rows="22" spellcheck="false" />
        <p class="hint">
          保存走草稿宽松校验：结构问题以 validation_issues 返回但不阻断保存；发布时执行严格 Schema +
          语义 + DAG 循环检测。已发布版本不可修改（修改需新建草稿）。
        </p>
        <p v-if="draftError" class="err" role="alert">{{ draftError }}</p>
        <div v-if="issues.length" class="issues">
          <h4 class="sub">校验提示（{{ issues.length }}）</h4>
          <ul>
            <li v-for="(it, i) in issues" :key="i">
              <code>{{ it.code }}</code>
              <span class="mono">{{ it.path }}</span>
              — {{ it.message }}
              <em v-if="it.severity">（{{ labelOf(ISSUE_SEVERITY_LABELS, it.severity) }}）</em>
            </li>
          </ul>
        </div>
      </div>
      <template #footer>
        <BaseButton @click="draftOpen = false">关闭</BaseButton>
        <BaseButton type="primary" :loading="draftSaving" @click="saveDraft">保存草稿</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 回放 -->
    <BaseDrawer
      v-model:open="replayOpen"
      :title="`回放 · ${replayTarget?.code ?? ''} v${replayTarget?.version ?? ''}`"
      :width="720"
    >
      <div class="form">
        <div class="form-row">
          <BaseInput v-model="replayForm.start" label="开始时间（ISO8601）" placeholder="2026-12-03T09:00:00" />
          <BaseInput v-model="replayForm.end" label="结束时间（ISO8601）" placeholder="2026-12-03T10:00:00" />
        </div>
        <BaseInput
          v-if="replayNeedsAsset"
          v-model="replayForm.assetId"
          label="回放对象标识（asset_id）"
          placeholder="填图谱节点的对象标识数字"
        />
        <div class="replay-actions">
          <BaseButton type="primary" :loading="replaying || replayMetaLoading" @click="runReplay">执行回放</BaseButton>
        </div>
        <p v-if="replayError" class="err" role="alert">{{ replayError }}</p>
        <template v-if="replayResult">
          <div class="result">
            <p>
              <span class="label">判定</span>
              <StatusTag
                :tone="replayResult.verdict === 'TRUE' ? 'critical' : replayResult.verdict === 'UNKNOWN' ? 'warning' : 'ok'"
                :text="labelOf(RULE_VERDICT_LABELS, replayResult.verdict)"
              />
              <span class="label spacing">结论</span>{{ labelOf(VERDICT_STATUS_LABELS, replayResult.conclusion) }}
              <span class="label spacing">动作</span>{{
                replayResult.notify_intent ? '发送通知'
                : replayResult.analysis_intent ? '生成分析任务'
                : replayResult.create_ticket_intent ? '建单（已下线）'
                : '无'
              }}
              <span class="label spacing">偏离基线</span>{{ replayResult.differs_from_baseline ? '是' : '否' }}
            </p>
            <p class="mono">window: {{ replayResult.window.start }} → {{ replayResult.window.end }}
              · 对象：{{ replayResult.window.asset_id != null ? `#${replayResult.window.asset_id}` : '全量' }}</p>
          </div>
          <h4 class="sub">条件明细 condition_details</h4>
          <pre class="json">{{ JSON.stringify(replayResult.condition_details, null, 2) }}</pre>
          <h4 class="sub">缺失证据 missing_evidence</h4>
          <pre class="json">{{ JSON.stringify(replayResult.missing_evidence, null, 2) }}</pre>
        </template>
      </div>
    </BaseDrawer>
  </ListPageTemplate>
</template>

<style scoped>
.row-actions {
  display: flex;
  gap: 6px;
  flex-wrap: nowrap;
}
.cross-link {
  margin: 0 0 12px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel);
  color: var(--txt-2);
  font-size: 12.5px;
  line-height: 1.6;
}
.cross-link a {
  color: var(--acc);
  text-decoration: none;
}
.cross-link a:hover {
  text-decoration: underline;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
/* 顶部筛选栏：标签在上、控件在下，与 BaseInput 保持同一结构与基线 */
.rules-filters {
  display: flex;
  align-items: flex-end;
  flex-wrap: wrap;
  gap: 10px;
  width: 100%;
}
.rules-filters .rules-filter-status {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 118px;
  margin: 0;
  color: var(--txt-2);
}
.rules-filter-status .rules-select {
  box-sizing: border-box;
  width: 100%;
  height: 38px;
  min-height: 38px;
  padding: 0 34px 0 12px;
  border-radius: 11px;
  border: 1px solid var(--field-edge, var(--line));
  background-color: var(--field-bg, var(--panel-2));
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 16 16' fill='none' stroke='%238d97a9' stroke-width='1.8' stroke-linecap='round'%3E%3Cpath d='M4 6l4 4 4-4'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 12px center;
  color: var(--txt);
  font: 400 14px/36px var(--font-ui);
  appearance: none;
  -webkit-appearance: none;
  cursor: pointer;
}
.rules-filter-status .rules-select option {
  background: var(--panel);
  color: var(--txt);
}
.rules-filters .rules-filter-submit {
  height: 38px;
  min-height: 38px;
}
.label {
  font-size: 12px;
  color: var(--txt-2);
  margin-right: 6px;
}
.mode-switch {
  display: flex;
  align-items: center;
  gap: 8px;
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
.hint {
  font-size: 12px;
  color: var(--txt-3);
  line-height: 1.6;
}
.err {
  font-size: 12px;
  color: var(--sev);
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
  color: var(--txt);
  margin-right: 6px;
}
.sub {
  margin-top: 8px;
  font-size: 13px;
  color: var(--txt);
}
.result {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12.5px;
  color: var(--txt-2);
}
.result .spacing {
  margin-left: 12px;
}
.replay-actions {
  display: flex;
  gap: 8px;
}
.json {
  max-height: 32vh;
  overflow: auto;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel-2);
  font: 12px/1.55 var(--font-mono);
  color: var(--txt-2);
  white-space: pre-wrap;
}
.visual {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.vsection {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.vtitle {
  font-size: 13px;
  color: var(--txt);
  display: flex;
  align-items: center;
  gap: 8px;
}
.inline-select {
  height: 26px;
  padding: 0 6px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12px;
}
.vgrid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.vfull {
  grid-column: 1 / -1;
}
.vfield {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--txt-2);
}
.vfield em {
  font-style: normal;
  color: var(--sev);
}
.vfield select,
.vfield input {
  height: 32px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
  font-family: var(--font-ui);
}
.vcheck {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--txt-2);
}
.vcheck .warn {
  font-style: normal;
  color: var(--warn);
}
.check-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
}
.condition-row {
  display: grid;
  grid-template-columns: 150px 1fr 1fr auto;
  gap: 8px;
  align-items: end;
  padding: 8px;
  border: 1px dashed var(--line);
  border-radius: 8px;
}
.range-row {
  display: flex;
  align-items: center;
  gap: 6px;
}
.range-row input {
  width: 100%;
}
.action-row {
  display: grid;
  grid-template-columns: 160px 1fr auto;
  gap: 8px;
  align-items: end;
}
</style>
