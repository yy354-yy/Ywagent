<script setup lang="ts">
/* 知识加工（M4-39）：可维护的清洗 / 语义分段策略
 * 链路：解析 → 清洗（本页策略）→ 语义分段 → 切分 → 向量索引
 * 后端：core/api/v1/knowledge.py + core/modules/knowledge/pipeline.py */
import { computed, onMounted, reactive, ref } from 'vue'
import { ApiClientError } from '@/api/client'
import { useToastStore } from '@/stores/toast'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseModal from '@/components/ui/BaseModal.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import {
  createCleanStrategy,
  deleteCleanStrategy,
  fetchCleanStrategies,
  fetchCleanStrategyOptions,
  previewCleanStrategy,
  updateCleanStrategy,
} from '@/api/endpoints'
import type {
  CleanPreviewDto,
  CleanStepDto,
  CleanStepType,
  CleanStrategyDto,
  CleanStrategyOptionsDto,
} from '@/api/types'

const toast = useToastStore()

/* ---------- 列表 ---------- */
const strategies = ref<CleanStrategyDto[]>([])
const options = ref<CleanStrategyOptionsDto>({
  stepTypes: [],
  modelRoutes: [],
  llmFailurePolicies: [],
})
const loading = ref(false)
const error = ref('')
const page = ref(1)

const activeCount = computed(
  () => strategies.value.filter((s) => s.status === 'ACTIVE').length,
)

function message(e: unknown, fallback: string): string {
  if (e instanceof ApiClientError) return e.message || fallback
  return e instanceof Error && e.message ? e.message : fallback
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    strategies.value = await fetchCleanStrategies()
  } catch (e) {
    error.value = message(e, '加载清洗策略失败')
  } finally {
    loading.value = false
  }
}

async function loadOptions(): Promise<void> {
  try {
    options.value = await fetchCleanStrategyOptions()
  } catch {
    /* 选项失败不阻断列表；编辑器会给出提示 */
  }
}

onMounted(() => {
  void load()
  void loadOptions()
})

function fmt(ts?: string | null): string {
  if (!ts) return '—'
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return '—'
  const p = (n: number): string => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function statusLabel(status: string): string {
  return status === 'ACTIVE' ? '启用' : '停用'
}

function policyLabel(policy: string): string {
  return policy === 'FAIL' ? '整篇失败' : '回退继续'
}

/* ---------- 步骤编辑模型 ---------- */
interface EditableStep extends CleanStepDto {
  key: number
  patternsText?: string
}

let stepSeq = 1

function nextKey(): number {
  stepSeq += 1
  return stepSeq
}

function stepTypeMeta(type: string): { label: string; description: string; disabled: boolean } {
  const found = options.value.stepTypes.find((s) => s.type === type)
  return found ?? { label: type, description: '', disabled: false }
}

function defaultStep(type: CleanStepType): EditableStep {
  const base: EditableStep = { key: nextKey(), type }
  if (type === 'EXCLUDE_LINES') base.patternsText = ''
  if (type === 'REGEX_REPLACE') {
    base.pattern = ''
    base.replacement = ''
    base.isRegex = true
  }
  if (type === 'LLM_CLEAN') {
    base.routeKey = null
    base.instruction = ''
    base.maxChars = 3000
  }
  if (type === 'LLM_SPLIT') {
    base.routeKey = null
    base.instruction = ''
    base.targetChars = 1200
  }
  return base
}

/* ---------- 编辑器 ---------- */
const editorOpen = ref(false)
const editingId = ref<number | null>(null)
const editingRevision = ref<number | null>(null)
const saving = ref(false)
const formError = ref('')

const draft = reactive({
  name: '',
  description: '',
  llmFailurePolicy: 'FALLBACK',
  steps: [] as EditableStep[],
})

const editorTitle = computed(() => (editingId.value ? '编辑清洗策略' : '新建清洗策略'))

function resetDraft(): void {
  draft.name = ''
  draft.description = ''
  draft.llmFailurePolicy = 'FALLBACK'
  draft.steps = []
  formError.value = ''
  preview.value = null
  previewError.value = ''
}

function openCreate(): void {
  editingId.value = null
  editingRevision.value = null
  resetDraft()
  draft.steps = [defaultStep('NORMALIZE'), defaultStep('HTML_MD')]
  editorOpen.value = true
}

function openEdit(row: CleanStrategyDto): void {
  editingId.value = row.cleanStrategyId
  editingRevision.value = row.revision
  resetDraft()
  draft.name = row.name
  draft.description = row.description ?? ''
  draft.llmFailurePolicy = row.llmFailurePolicy || 'FALLBACK'
  draft.steps = row.steps.map((s) => ({
    ...s,
    key: nextKey(),
    patternsText: (s.patterns ?? []).join('\n'),
  }))
  editorOpen.value = true
}

function addStep(type: string): void {
  if (stepTypeMeta(type).disabled) {
    toast.error(`${stepTypeMeta(type).label}尚未接入，当前不可选`)
    return
  }
  draft.steps.push(defaultStep(type as CleanStepType))
}

function moveStep(index: number, delta: number): void {
  const target = index + delta
  if (target < 0 || target >= draft.steps.length) return
  const rows = draft.steps
  const [item] = rows.splice(index, 1)
  rows.splice(target, 0, item)
}

function removeStep(index: number): void {
  draft.steps.splice(index, 1)
}

function toSaveSteps(): CleanStepDto[] {
  return draft.steps.map((s) => {
    const out: CleanStepDto = { type: s.type }
    if (s.type === 'EXCLUDE_LINES') {
      out.patterns = (s.patternsText ?? '')
        .split('\n')
        .map((v) => v.trim())
        .filter(Boolean)
    }
    if (s.type === 'REGEX_REPLACE') {
      out.pattern = s.pattern ?? ''
      out.replacement = s.replacement ?? ''
      out.isRegex = s.isRegex !== false
    }
    if (s.type === 'LLM_CLEAN' || s.type === 'LLM_SPLIT') {
      out.routeKey = s.routeKey ?? null
      out.instruction = s.instruction ?? ''
      if (s.type === 'LLM_CLEAN') out.maxChars = Number(s.maxChars) || 3000
      else out.targetChars = Number(s.targetChars) || 1200
    }
    return out
  })
}

function validateDraft(): string {
  if (!draft.name.trim()) return '请填写策略名称'
  if (!draft.steps.length) return '至少添加一个清洗步骤'
  for (const [index, step] of draft.steps.entries()) {
    const label = `第 ${index + 1} 步（${stepTypeMeta(step.type).label}）`
    if (step.type === 'EXCLUDE_LINES' && !(step.patternsText ?? '').trim()) {
      return `${label}还没有填写排除规则`
    }
    if (step.type === 'REGEX_REPLACE' && !(step.pattern ?? '').trim()) {
      return `${label}还没有填写匹配内容`
    }
    if (step.type === 'LLM_CLEAN') {
      const value = Number(step.maxChars)
      if (!Number.isFinite(value) || value < 500 || value > 6000) {
        return `${label}的单次字符数需在 500 ~ 6000 之间`
      }
    }
    if (step.type === 'LLM_SPLIT') {
      const value = Number(step.targetChars)
      if (!Number.isFinite(value) || value < 200 || value > 4000) {
        return `${label}的目标段长需在 200 ~ 4000 之间`
      }
    }
  }
  return ''
}

async function save(): Promise<void> {
  formError.value = validateDraft()
  if (formError.value) return
  saving.value = true
  try {
    const steps = toSaveSteps()
    if (editingId.value) {
      await updateCleanStrategy(editingId.value, {
        name: draft.name.trim(),
        description: draft.description.trim() || null,
        steps,
        llmFailurePolicy: draft.llmFailurePolicy,
        expectedRevision: editingRevision.value ?? undefined,
      })
      toast.success(`策略「${draft.name.trim()}」已更新`)
    } else {
      await createCleanStrategy({
        name: draft.name.trim(),
        description: draft.description.trim() || null,
        steps,
        llmFailurePolicy: draft.llmFailurePolicy,
      })
      toast.success(`策略「${draft.name.trim()}」已创建`)
    }
    editorOpen.value = false
    await load()
  } catch (e) {
    formError.value = message(e, '保存失败')
  } finally {
    saving.value = false
  }
}

/* ---------- 试运行 ---------- */
const SAMPLE_TEXT = `智能运维助手 技术方案

第 1 页

## 2.1 五层逻辑架构与依赖约束
智能体层负责对话编排、工具选择与答案组织；模型层统一封装对话、向量化与重排能力；
知识层负责文档解析、清洗、切分与检索。各层通过统一协议解耦，便于离线内网部署。

[广告] 本文档仅用于内部培训，请勿外传。
Page 2

## 2.2 数据层
数据层包含关系库、向量库与对象存储。关系库保存配置与状态，向量库保存分段向量，
对象存储保存原始文档与附件。`

const sampleText = ref(SAMPLE_TEXT)
const preview = ref<CleanPreviewDto | null>(null)
const previewError = ref('')
const previewBusy = ref(false)
const previewTab = ref<'diff' | 'sections' | 'trace'>('diff')

function loadSample(): void {
  sampleText.value = SAMPLE_TEXT
}

async function runPreview(): Promise<void> {
  previewError.value = ''
  if (!sampleText.value.trim()) {
    previewError.value = '请先粘贴一段样本文本'
    return
  }
  if (!draft.steps.length) {
    previewError.value = '至少添加一个清洗步骤后再试运行'
    return
  }
  previewBusy.value = true
  try {
    const out = await previewCleanStrategy({
      text: sampleText.value,
      steps: toSaveSteps(),
      llmFailurePolicy: draft.llmFailurePolicy,
    })
    preview.value = out
    previewTab.value = 'diff'
  } catch (e) {
    previewError.value = message(e, '试运行失败')
  } finally {
    previewBusy.value = false
  }
}

/* ---------- 删除 ---------- */
const deleteOpen = ref(false)
const deleteTarget = ref<CleanStrategyDto | null>(null)
const deleting = ref(false)

function askDelete(row: CleanStrategyDto): void {
  deleteTarget.value = row
  deleteOpen.value = true
}

async function confirmDelete(): Promise<void> {
  if (!deleteTarget.value) return
  deleting.value = true
  try {
    await deleteCleanStrategy(deleteTarget.value.cleanStrategyId)
    toast.success(`策略「${deleteTarget.value.name}」已删除（已上传文档使用步骤快照，不受影响）`)
    deleteOpen.value = false
    deleteTarget.value = null
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  } finally {
    deleting.value = false
  }
}

/* ---------- 试运行弹窗（列表行内快速预览已保存策略） ---------- */
const quickOpen = ref(false)
const quickTarget = ref<CleanStrategyDto | null>(null)
const quickText = ref(SAMPLE_TEXT)
const quickResult = ref<CleanPreviewDto | null>(null)
const quickError = ref('')
const quickBusy = ref(false)

function openQuick(row: CleanStrategyDto): void {
  quickTarget.value = row
  quickText.value = SAMPLE_TEXT
  quickResult.value = null
  quickError.value = ''
  quickOpen.value = true
}

async function runQuick(): Promise<void> {
  if (!quickTarget.value) return
  quickError.value = ''
  quickBusy.value = true
  try {
    quickResult.value = await previewCleanStrategy({
      text: quickText.value,
      strategyId: quickTarget.value.cleanStrategyId,
    })
  } catch (e) {
    quickError.value = message(e, '试运行失败')
  } finally {
    quickBusy.value = false
  }
}
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="知识加工"
    desc="在切分之前清洗文档：去页眉页脚与噪声、用大模型纠错与语义分段，再交给知识库切分和索引。"
    :total="strategies.length"
    :page-size="Math.max(1, strategies.length)"
    :loading="loading"
  >
    <template #actions>
      <BaseButton type="primary" @click="openCreate">新建清洗策略</BaseButton>
      <BaseButton @click="load">刷新</BaseButton>
    </template>

    <template #filters>
      <span class="caption">
        已启用 {{ activeCount }} 个策略 · 上传文档时在「知识库 → 上传」里选择策略，先清洗再切分
      </span>
    </template>

    <div class="flow-guide">
      <span><b>1 解析</b> PDF / Word / Markdown 抽文本与章节</span>
      <span><b>2 清洗</b> 本页策略：规则步骤 + 大模型步骤按顺序执行</span>
      <span><b>3 语义分段</b> 长章节在语义完整处分段（可选）</span>
      <span><b>4 切分索引</b> 按知识库分段配置切块并向量化</span>
    </div>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <EmptyState
      v-else-if="!loading && !strategies.length"
      text="还没有自定义清洗策略"
      hint="先建一个策略：基础归一化 + 排除目录行 + 大模型清洗，上传时即可复用"
    >
      <BaseButton type="primary" @click="openCreate">新建清洗策略</BaseButton>
    </EmptyState>

    <div v-else class="strategy-grid">
      <article v-for="row in strategies" :key="row.cleanStrategyId" class="strategy-card">
        <header class="strategy-card__head">
          <div class="strategy-card__title">
            <h3>{{ row.name }}</h3>
            <span class="badge" :class="row.status === 'ACTIVE' ? 'badge--ok' : 'badge--off'">
              {{ statusLabel(row.status) }}
            </span>
          </div>
          <span class="caption">v{{ row.revision }} · {{ fmt(row.updatedAt) }}</span>
        </header>

        <p v-if="row.description" class="strategy-card__desc">{{ row.description }}</p>
        <p v-else class="strategy-card__desc strategy-card__desc--muted">未填写说明</p>

        <div class="step-chips">
          <span v-for="(step, index) in row.steps" :key="index" class="step-chip">
            <i>{{ index + 1 }}</i>{{ stepTypeMeta(step.type).label }}
          </span>
        </div>

        <footer class="strategy-card__foot">
          <span class="caption">大模型失败：{{ policyLabel(row.llmFailurePolicy) }}</span>
          <div class="actions">
            <BaseButton @click="openQuick(row)">试运行</BaseButton>
            <BaseButton @click="openEdit(row)">编辑</BaseButton>
            <BaseButton type="danger" @click="askDelete(row)">删除</BaseButton>
          </div>
        </footer>
      </article>
    </div>

    <!-- ================= 编辑器 ================= -->
    <BaseModal
      v-model:open="editorOpen"
      :title="editorTitle"
      description="步骤按从上到下顺序执行；大模型步骤选择模型路由，不需要填写任何 ID。"
      :width="1040"
    >
      <div class="editor">
        <div class="form-grid">
          <BaseInput v-model="draft.name" label="策略名称" placeholder="例如：技术方案清洗（去页眉 + 语义分段）" />
          <label class="field">
            <span class="field__label">大模型失败时</span>
            <select v-model="draft.llmFailurePolicy" class="select">
              <option v-for="p in options.llmFailurePolicies" :key="p.value" :value="p.value">
                {{ p.label }}
              </option>
            </select>
            <span class="field__hint">
              {{ options.llmFailurePolicies.find((p) => p.value === draft.llmFailurePolicy)?.desc ?? '' }}
            </span>
          </label>
        </div>
        <label class="field">
          <span class="field__label">策略说明（可选）</span>
          <input v-model="draft.description" class="input" maxlength="512" placeholder="写清楚这个策略适合哪类文档" />
        </label>

        <section class="editor__section">
          <header class="editor__section-head">
            <div>
              <strong>清洗步骤</strong>
              <span class="caption">共 {{ draft.steps.length }} 步 · 从上到下执行</span>
            </div>
          </header>

          <div v-if="!draft.steps.length" class="step-empty">
            还没有步骤，从下方「添加步骤」开始；建议先「基础归一化」再按需叠加。
          </div>

          <div v-for="(step, index) in draft.steps" :key="step.key" class="step-row">
            <div class="step-row__head">
              <span class="step-row__index">{{ index + 1 }}</span>
              <div class="step-row__name">
                <b>{{ stepTypeMeta(step.type).label }}</b>
                <span class="caption">{{ stepTypeMeta(step.type).description }}</span>
              </div>
              <div class="step-row__ops">
                <button type="button" class="icon-btn" :disabled="index === 0" title="上移" @click="moveStep(index, -1)">↑</button>
                <button type="button" class="icon-btn" :disabled="index === draft.steps.length - 1" title="下移" @click="moveStep(index, 1)">↓</button>
                <button type="button" class="icon-btn icon-btn--danger" title="删除该步骤" @click="removeStep(index)">×</button>
              </div>
            </div>

            <div v-if="step.type === 'EXCLUDE_LINES'" class="step-row__body">
              <label class="field">
                <span class="field__label">整行排除规则（每行一条正则）</span>
                <textarea
                  v-model="step.patternsText"
                  class="textarea"
                  rows="3"
                  placeholder="^目\s*录$&#10;^第\s*\d+\s*页$&#10;内部资料.*请勿外传"
                />
                <span class="field__hint">整行匹配成功即删除该行；例如目录占位、页脚声明、水印行。</span>
              </label>
            </div>

            <div v-else-if="step.type === 'REGEX_REPLACE'" class="step-row__body form-grid">
              <label class="field">
                <span class="field__label">匹配内容</span>
                <input v-model="step.pattern" class="input mono" placeholder="例如：\s{2,}" />
              </label>
              <label class="field">
                <span class="field__label">替换为</span>
                <input v-model="step.replacement" class="input mono" placeholder="留空表示删除" />
              </label>
              <label class="checkbox">
                <input v-model="step.isRegex" type="checkbox" />
                <span>按正则匹配（取消则按纯文本替换）</span>
              </label>
            </div>

            <div v-else-if="step.type === 'LLM_CLEAN'" class="step-row__body form-grid">
              <label class="field">
                <span class="field__label">模型路由</span>
                <select v-model="step.routeKey" class="select">
                  <option v-for="r in options.modelRoutes" :key="String(r.routeKey)" :value="r.routeKey">
                    {{ r.label }}<template v-if="r.modelName"> · {{ r.modelName }}</template>
                  </option>
                </select>
                <span class="field__hint">只列出已启用的对话模型路由；「平台默认」即模型配置里的默认对话路由。</span>
              </label>
              <label class="field">
                <span class="field__label">单次送入字符数</span>
                <input v-model.number="step.maxChars" class="input" type="number" min="500" max="6000" step="100" />
                <span class="field__hint">超长章节会按段落切开分多次调用，500 ~ 6000。</span>
              </label>
              <label class="field field--wide">
                <span class="field__label">补充要求（可选）</span>
                <textarea v-model="step.instruction" class="textarea" rows="2" placeholder="例如：保留表格行，删除所有英文页脚" />
              </label>
            </div>

            <div v-else-if="step.type === 'LLM_SPLIT'" class="step-row__body form-grid">
              <label class="field">
                <span class="field__label">模型路由</span>
                <select v-model="step.routeKey" class="select">
                  <option v-for="r in options.modelRoutes" :key="String(r.routeKey)" :value="r.routeKey">
                    {{ r.label }}<template v-if="r.modelName"> · {{ r.modelName }}</template>
                  </option>
                </select>
              </label>
              <label class="field">
                <span class="field__label">目标段长（字）</span>
                <input v-model.number="step.targetChars" class="input" type="number" min="200" max="4000" step="100" />
                <span class="field__hint">章节超过该长度才调用模型分段；模型异常时自动回退机械切分。</span>
              </label>
              <label class="field field--wide">
                <span class="field__label">分段要求（可选）</span>
                <textarea v-model="step.instruction" class="textarea" rows="2" placeholder="例如：按主题分段，同一个操作步骤不要拆开" />
              </label>
            </div>

            <div v-else class="step-row__body">
              <span class="caption">该步骤无需参数，直接按顺序执行。</span>
            </div>
          </div>

          <div class="add-steps">
            <span class="caption">添加步骤</span>
            <div class="add-steps__row">
              <button
                v-for="t in options.stepTypes"
                :key="t.type"
                type="button"
                class="add-chip"
                :class="{ 'is-disabled': t.disabled }"
                :title="t.description"
                @click="addStep(t.type)"
              >
                + {{ t.label }}
              </button>
            </div>
          </div>
        </section>

        <section class="editor__section">
          <header class="editor__section-head">
            <div>
              <strong>试运行</strong>
              <span class="caption">只做清洗与分段预览，不入库、不调用向量化</span>
            </div>
            <div class="actions">
              <BaseButton @click="loadSample">载入示例</BaseButton>
              <BaseButton type="primary" :loading="previewBusy" @click="runPreview">运行当前步骤</BaseButton>
            </div>
          </header>

          <textarea v-model="sampleText" class="textarea sample" rows="6" placeholder="粘贴一段真实文档内容，看看每一步删掉了什么" />
          <p v-if="previewError" class="form-error">{{ previewError }}</p>

          <div v-if="preview" class="preview">
            <div class="preview__stats">
              <div><span>字符</span><b>{{ preview.charsBefore }} → {{ preview.charsAfter }}</b></div>
              <div><span>语义段</span><b>{{ preview.sectionCount }}</b></div>
              <div><span>步骤</span><b>{{ preview.trace.length }}</b></div>
              <div><span>警告</span><b :class="{ 'is-warn': preview.warnings.length }">{{ preview.warnings.length }}</b></div>
            </div>

            <div v-if="preview.warnings.length" class="warnings">
              <p v-for="(w, i) in preview.warnings" :key="i">{{ w }}</p>
            </div>

            <div class="tabs">
              <button type="button" :class="{ active: previewTab === 'diff' }" @click="previewTab = 'diff'">前后对照</button>
              <button type="button" :class="{ active: previewTab === 'sections' }" @click="previewTab = 'sections'">分段结果</button>
              <button type="button" :class="{ active: previewTab === 'trace' }" @click="previewTab = 'trace'">步骤耗时</button>
            </div>

            <div v-if="previewTab === 'diff'" class="diff">
              <div class="diff__pane">
                <span class="caption">清洗前</span>
                <pre>{{ preview.before }}</pre>
              </div>
              <div class="diff__pane">
                <span class="caption">清洗后</span>
                <pre>{{ preview.after }}</pre>
              </div>
            </div>

            <div v-else-if="previewTab === 'sections'" class="section-list">
              <div v-for="(sec, i) in preview.sections" :key="i" class="section-item">
                <div class="section-item__head">
                  <b>{{ sec.sectionPath }}</b>
                  <span class="caption">{{ sec.chars }} 字</span>
                </div>
                <p>{{ sec.preview }}</p>
              </div>
            </div>

            <div v-else class="trace">
              <div v-for="(t, i) in preview.trace" :key="i" class="trace__row">
                <span class="trace__idx">{{ i + 1 }}</span>
                <b>{{ t.label }}</b>
                <span class="mono">{{ t.durationMs }} ms</span>
                <span class="caption">{{ t.charsBefore }} → {{ t.charsAfter }} 字 · {{ t.sectionCount }} 段</span>
                <span v-if="t.warnings.length" class="trace__warn" :title="t.warnings.join('；')">警告</span>
              </div>
            </div>
          </div>
        </section>

        <p v-if="formError" class="form-error">{{ formError }}</p>
      </div>

      <template #footer>
        <BaseButton @click="editorOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="save">
          {{ editingId ? '保存修改' : '创建策略' }}
        </BaseButton>
      </template>
    </BaseModal>

    <!-- ================= 快速试运行 ================= -->
    <BaseModal
      v-model:open="quickOpen"
      :title="`试运行 · ${quickTarget?.name ?? ''}`"
      description="使用该策略已保存的步骤处理样本文本，不会影响任何文档。"
      :width="900"
    >
      <div class="editor">
        <textarea v-model="quickText" class="textarea sample" rows="6" />
        <div class="actions">
          <BaseButton type="primary" :loading="quickBusy" @click="runQuick">运行</BaseButton>
        </div>
        <p v-if="quickError" class="form-error">{{ quickError }}</p>
        <div v-if="quickResult" class="preview">
          <div class="preview__stats">
            <div><span>字符</span><b>{{ quickResult.charsBefore }} → {{ quickResult.charsAfter }}</b></div>
            <div><span>语义段</span><b>{{ quickResult.sectionCount }}</b></div>
            <div><span>警告</span><b :class="{ 'is-warn': quickResult.warnings.length }">{{ quickResult.warnings.length }}</b></div>
          </div>
          <div v-if="quickResult.warnings.length" class="warnings">
            <p v-for="(w, i) in quickResult.warnings" :key="i">{{ w }}</p>
          </div>
          <div class="diff">
            <div class="diff__pane">
              <span class="caption">清洗前</span>
              <pre>{{ quickResult.before }}</pre>
            </div>
            <div class="diff__pane">
              <span class="caption">清洗后</span>
              <pre>{{ quickResult.after }}</pre>
            </div>
          </div>
        </div>
      </div>
    </BaseModal>

    <!-- ================= 删除确认 ================= -->
    <BaseModal v-model:open="deleteOpen" title="删除清洗策略" :width="480">
      <p class="confirm-text">
        确定删除策略「{{ deleteTarget?.name }}」吗？已上传的文档保存的是步骤快照，不会被重新清洗；
        之后上传文档将不能再选择该策略。
      </p>
      <template #footer>
        <BaseButton @click="deleteOpen = false">取消</BaseButton>
        <BaseButton type="danger" :loading="deleting" @click="confirmDelete">确认删除</BaseButton>
      </template>
    </BaseModal>
  </ListPageTemplate>
</template>

<style scoped>
.flow-guide {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 22px;
  padding: 9px 14px;
  border-radius: 13px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(145, 168, 204, 0.045);
  color: var(--txt-3);
  font-size: 11.5px;
}
.flow-guide b {
  color: var(--txt-2);
  font-weight: 600;
  margin-right: 4px;
}
.strategy-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
  gap: 12px;
}
.strategy-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 15px 16px 13px;
  border: 1px solid var(--glass-line);
  border-radius: 16px;
  background: var(--surface);
  box-shadow: var(--edge), var(--e1);
  transition: border-color 180ms var(--ease), transform 180ms var(--ease),
    box-shadow 180ms var(--ease);
}
.strategy-card:hover {
  border-color: var(--line-strong);
  transform: translateY(-1px);
  box-shadow: var(--edge), var(--e2);
}
.strategy-card__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.strategy-card__title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.strategy-card__title h3 {
  font-size: 14px;
  font-weight: 660;
  letter-spacing: -0.01em;
  color: var(--txt);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.strategy-card__desc {
  font-size: 12px;
  line-height: 1.65;
  color: var(--txt-2);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 20px;
}
.strategy-card__desc--muted {
  color: var(--txt-3);
}
.step-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.step-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px 3px 5px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11px;
}
.step-chip i {
  display: grid;
  place-items: center;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: rgba(145, 168, 204, 0.16);
  color: var(--acc);
  font-style: normal;
  font-size: 10px;
}
.strategy-card__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 4px;
  border-top: 1px solid var(--line);
}
.actions {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
}
.badge {
  flex: none;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 10.5px;
  line-height: 1.5;
  border: 1px solid transparent;
}
.badge--ok {
  color: var(--ok);
  background: rgba(122, 205, 176, 0.12);
  border-color: rgba(122, 205, 176, 0.28);
}
.badge--off {
  color: var(--txt-3);
  background: rgba(187, 188, 203, 0.08);
  border-color: var(--line);
}

/* ---------- 编辑器 ---------- */
.editor {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.form-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}
.field--wide {
  grid-column: 1 / -1;
}
.field__label {
  font-size: 10.5px;
  letter-spacing: 0.04em;
  color: var(--txt-3);
}
.field__hint {
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--txt-3);
}
.input,
.select,
.textarea {
  width: 100%;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  color: var(--txt);
  font-family: var(--font-ui);
  font-size: 12.5px;
  transition: border-color 160ms var(--ease), box-shadow 160ms var(--ease);
}
.input,
.select {
  height: 34px;
  padding: 0 10px;
}
.textarea {
  padding: 8px 10px;
  line-height: 1.65;
  resize: vertical;
}
.input:focus,
.select:focus,
.textarea:focus {
  outline: none;
  border-color: var(--acc);
  box-shadow: 0 0 0 3px var(--acc-12);
}
.select option {
  background: var(--pearl-deep);
  color: var(--txt);
}
.mono {
  font-family: var(--font-mono);
}
.checkbox {
  grid-column: 1 / -1;
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: var(--txt-2);
}
.editor__section {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 13px 14px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.018);
}
.editor__section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}
.editor__section-head strong {
  font-size: 12.5px;
  font-weight: 640;
  color: var(--txt);
  margin-right: 8px;
}
.step-empty {
  padding: 18px;
  border: 1px dashed var(--line-strong);
  border-radius: 11px;
  color: var(--txt-3);
  font-size: 12px;
  text-align: center;
}
.step-row {
  border: 1px solid var(--glass-line-soft);
  border-radius: 12px;
  background: rgba(11, 15, 21, 0.55);
  overflow: hidden;
}
.step-row__head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 11px;
  border-bottom: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.022);
}
.step-row__index {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  flex: none;
  border-radius: 50%;
  background: rgba(145, 168, 204, 0.14);
  color: var(--acc);
  font-size: 11px;
}
.step-row__name {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}
.step-row__name b {
  font-size: 12.5px;
  font-weight: 620;
  color: var(--txt);
}
.step-row__ops {
  display: flex;
  gap: 4px;
  flex: none;
}
.icon-btn {
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  border-radius: 7px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--txt-2);
  font-size: 13px;
  cursor: pointer;
  transition: background 150ms ease, color 150ms ease, border-color 150ms ease;
}
.icon-btn:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.07);
  color: var(--txt);
}
.icon-btn:disabled {
  opacity: 0.32;
  cursor: not-allowed;
}
.icon-btn--danger:hover:not(:disabled) {
  color: var(--sev);
  border-color: var(--sev);
  background: var(--sev-bg);
}
.step-row__body {
  padding: 11px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.add-steps {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding-top: 4px;
}
.add-steps__row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.add-chip {
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11.5px;
  cursor: pointer;
  transition: background 150ms ease, border-color 150ms ease, color 150ms ease;
}
.add-chip:hover {
  border-color: var(--acc);
  color: var(--txt);
  background: rgba(145, 168, 204, 0.1);
}
.add-chip.is-disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
.sample {
  min-height: 120px;
  font-family: var(--font-mono);
  font-size: 12px;
}
.preview {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.preview__stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.preview__stats > div {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.02);
}
.preview__stats span {
  font-size: 10.5px;
  color: var(--txt-3);
}
.preview__stats b {
  font-size: 13px;
  font-weight: 620;
  color: var(--txt);
  font-variant-numeric: tabular-nums;
}
.preview__stats b.is-warn {
  color: var(--warn);
}
.warnings {
  padding: 8px 11px;
  border-radius: 10px;
  border: 1px solid rgba(214, 178, 108, 0.35);
  background: rgba(214, 178, 108, 0.08);
  color: var(--warn);
  font-size: 11.5px;
  line-height: 1.6;
}
.tabs {
  display: flex;
  gap: 4px;
  padding: 3px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.18);
  width: fit-content;
}
.tabs button {
  padding: 5px 12px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--txt-3);
  font-size: 11.5px;
  cursor: pointer;
  transition: background 150ms ease, color 150ms ease;
}
.tabs button.active {
  background: rgba(255, 255, 255, 0.08);
  color: var(--txt);
}
.diff {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 10px;
}
.diff__pane {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}
.diff__pane pre {
  margin: 0;
  max-height: 280px;
  overflow: auto;
  padding: 10px 11px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(5, 8, 12, 0.6);
  color: var(--txt-2);
  font-family: var(--font-mono);
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}
.section-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  max-height: 300px;
  overflow: auto;
}
.section-item {
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.02);
}
.section-item__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}
.section-item__head b {
  font-size: 12px;
  color: var(--txt);
  font-weight: 600;
}
.section-item p {
  margin-top: 4px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--txt-3);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.trace {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.trace__row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.02);
  font-size: 11.5px;
  color: var(--txt-2);
}
.trace__idx {
  display: grid;
  place-items: center;
  width: 18px;
  height: 18px;
  flex: none;
  border-radius: 50%;
  background: rgba(145, 168, 204, 0.14);
  color: var(--acc);
  font-size: 10px;
}
.trace__row b {
  color: var(--txt);
  font-weight: 600;
}
.trace__warn {
  margin-left: auto;
  color: var(--warn);
  font-size: 10.5px;
}
.form-error {
  margin: 0;
  padding: 8px 11px;
  border-radius: 9px;
  border: 1px solid rgba(214, 108, 108, 0.4);
  background: rgba(214, 108, 108, 0.09);
  color: var(--sev);
  font-size: 12px;
}
.confirm-text {
  font-size: 12.5px;
  line-height: 1.75;
  color: var(--txt-2);
}
@media (max-width: 860px) {
  .form-grid,
  .diff {
    grid-template-columns: minmax(0, 1fr);
  }
  .preview__stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
