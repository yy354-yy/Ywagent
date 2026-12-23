<script setup lang="ts">
/* 知识流水线模板新建/编辑弹窗：名称/描述/启用、模型路由、默认分段参数与边界、LLM 回退策略。
 * CAS 冲突 COMMON-1409 提示刷新；校验/服务端字段错误 COMMON-0422 映射到字段。 */
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import { createKnowledgePipeline, updateKnowledgePipeline } from '@/api/endpoints'
import { ApiClientError } from '@/api/client'
import type { PipelineSaveBody as ApiPipelineSaveBody } from '@/api/types'
import {
  buildPipelinePayload,
  extractPipelinePolicy,
  hydratePipelineForm,
  modelRouteSelectOptions,
  modeDescription,
  normalizePipelinePolicy,
  parseValidationDetails,
  routeOptionLabel,
  validatePipelineForm,
  type PipelineForm,
  type PipelineOptions,
  type PipelinePolicy,
} from '@/utils/knowledgePipeline'

const open = defineModel<boolean>('open', { default: false })

const props = defineProps<{
  pipeline: Record<string, unknown> | null
  options: PipelineOptions
}>()

const emit = defineEmits<{ saved: [pipeline: Record<string, unknown>]; conflict: [] }>()

const toast = useToastStore()
const router = useRouter()
const saving = ref(false)
const error = ref('')
const fieldErrors = ref<Record<string, string>>({})
const form = reactive<PipelineForm>(hydratePipelineForm(null, props.options))

const editing = computed(() => Boolean(props.pipeline && pipelineIdOf(props.pipeline)))
const routes = computed(() => modelRouteSelectOptions(props.options))
const existingPolicy = computed<PipelinePolicy>(() =>
  normalizePipelinePolicy(props.pipeline ? extractPipelinePolicy(props.pipeline) : {}, props.options),
)

function pipelineIdOf(p: Record<string, unknown>): number | null {
  const raw = p.pipelineId ?? p.pipeline_id ?? p.id
  const n = Number(raw)
  return Number.isFinite(n) && n > 0 ? n : null
}

function revisionOf(p: Record<string, unknown>): number {
  const n = Number(p.revision)
  return Number.isFinite(n) && n >= 0 ? Math.trunc(n) : 0
}

function resetForm(): void {
  Object.assign(form, hydratePipelineForm(props.pipeline, props.options))
  error.value = ''
  fieldErrors.value = {}
  onPresetChange(false)
}

watch(
  [open, () => props.pipeline],
  ([isOpen]) => {
    if (isOpen) resetForm()
  },
  { immediate: true },
)

watch(
  () => props.options,
  () => {
    if (open.value) resetForm()
  },
)

function onPresetChange(syncSeparator: boolean | Event = true): void {
  const sync = typeof syncSeparator === 'boolean' ? syncSeparator : true
  if (!sync) {
    if (form.defaultSeparatorPreset !== 'CUSTOM') {
      const preset = props.options.separatorPresets.find((p) => p.value === form.defaultSeparatorPreset)
      if (preset) form.defaultSeparator = preset.separator
    }
    return
  }
  const preset = props.options.separatorPresets.find((p) => p.value === form.defaultSeparatorPreset)
  if (preset && form.defaultSeparatorPreset !== 'CUSTOM') form.defaultSeparator = preset.separator
}

function err(key: keyof PipelineForm): string {
  return fieldErrors.value[key] ?? ''
}

const cleanStrategyOptions = computed(() => props.options.cleanStrategyOptions)
const cleanDesc = computed(
  () => cleanStrategyOptions.value.find((o) => o.value === form.cleanStrategy)?.desc ?? '',
)
const selectedCleanLibrary = computed(
  () => props.options.cleanLibrary.find((s) => s.id === form.cleanStrategyId) ?? null,
)
const selectedCleanDisabled = computed(
  () => Boolean(selectedCleanLibrary.value && selectedCleanLibrary.value.status !== 'ACTIVE'),
)

function addCleanRule(): void {
  form.cleanCustomRules.push({ pattern: '', replacement: '', isRegex: true })
}

function removeCleanRule(index: number): void {
  form.cleanCustomRules.splice(index, 1)
}

function gotoCleanLibrary(): void {
  open.value = false
  void router.push('/knowledge-clean')
}

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

async function save(): Promise<void> {
  error.value = ''
  const errors = validatePipelineForm(form, props.options)
  fieldErrors.value = errors
  if (Object.keys(errors).length) {
    error.value = '请修正表单中标红的字段后再保存'
    return
  }
  const id = props.pipeline ? pipelineIdOf(props.pipeline) : null
  let payload
  try {
    payload = buildPipelinePayload(
      form,
      props.options,
      existingPolicy.value,
      id ? revisionOf(props.pipeline as Record<string, unknown>) : undefined,
    )
  } catch (e) {
    error.value = message(e, '模板校验失败')
    return
  }
  saving.value = true
  try {
    const saved = id
      ? await updateKnowledgePipeline(id, payload as unknown as ApiPipelineSaveBody)
      : await createKnowledgePipeline(payload as unknown as ApiPipelineSaveBody)
    toast.success(id ? '已保存流水线模板' : '已创建流水线模板')
    emit('saved', (saved ?? {}) as unknown as Record<string, unknown>)
    open.value = false
  } catch (e) {
    if (e instanceof ApiClientError && e.code === 'COMMON-1409') {
      toast.error('模板已被他人修改，已刷新，请核对后重试')
      emit('conflict')
      open.value = false
      return
    }
    if (e instanceof ApiClientError && e.code === 'COMMON-0422') {
      const parsed = parseValidationDetails(e.details)
      fieldErrors.value = { ...errors, ...parsed.fields }
      error.value = parsed.summary || e.message || '模板参数不合法'
      return
    }
    error.value = message(e, '保存流水线模板失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <BaseDrawer
    v-model:open="open"
    :title="editing ? `编辑流水线模板${form.name ? ` · ${form.name}` : ''}` : '新建流水线模板'"
    :width="880"
  >
    <form class="form" @submit.prevent="save">
      <p class="hint">
        模板保存后立即对后续通过该流水线上传的文档生效；历史文档使用上传时的决策快照，不会被重新切分。
        模型路由选「平台默认对话路由」时走模型配置里的默认对话路由。
      </p>

      <section class="section">
        <h4>基础信息</h4>
        <div class="grid-2">
          <BaseInput v-model="form.name" label="模板名称" placeholder="例如：默认知识流水线" :error="err('name')" :disabled="saving" />
          <div class="switch-field">
            <span class="label">启用与默认</span>
            <BaseSwitch v-model="form.enabled" label="启用该流水线模板" :disabled="saving">启用（可在上传页选择）</BaseSwitch>
            <BaseSwitch v-model="form.isDefault" label="设为默认模板" :disabled="saving">设为默认（只上传文档、不显式指定模板时自动走该模板）</BaseSwitch>
          </div>
        </div>
        <label class="field">
          <span class="label">描述（可选）</span>
          <textarea v-model="form.description" class="textarea" rows="2" maxlength="512" placeholder="说明该模板适合哪类文档" :disabled="saving" />
          <span v-if="err('description')" class="field-error">{{ err('description') }}</span>
        </label>
        <label class="field">
          <span class="label">模型路由（LLM 规划分段参数使用）</span>
          <select v-model="form.modelRouteKey" class="select" :disabled="saving">
            <option v-for="r in routes" :key="String(r.routeKey ?? '__default__')" :value="r.routeKey ?? ''">
              {{ routeOptionLabel(r) }}
            </option>
          </select>
          <span class="field-note">只列已启用的对话模型路由；留空/选平台默认即模型配置里的默认对话路由。</span>
          <span v-if="err('modelRouteKey')" class="field-error">{{ err('modelRouteKey') }}</span>
        </label>
      </section>

      <section class="section">
        <h4>默认分段参数</h4>
        <p class="hint">
          LLM 仅规划 mode / separator_preset / separator / chunk_size / overlap / reason / confidence；
          父段最大字数来自模板兜底，不来自 LLM 规划。模型失败或输出非法时按回退策略处理并记录 fallback_reason。
          已知限制：父段参数当前仅校验/记录，切分仍按章节，不按 parent_size 截断。
        </p>
        <div class="grid-2">
          <label class="field">
            <span class="label">默认分段方式</span>
            <select v-model="form.defaultMode" class="select" :disabled="saving">
              <option v-for="m in options.modes" :key="m.value" :value="m.value">{{ m.label }}（{{ m.value }}）</option>
            </select>
            <span v-if="modeDescription(form.defaultMode, options)" class="field-note">
              {{ modeDescription(form.defaultMode, options) }}
            </span>
            <span class="field-note">
              仅支持 options.modes / allowed_modes 中的分段方式；运行时按标题/按语义/按问答若无法命中结构会回退 GENERAL 并记录原因。
            </span>
            <span v-if="err('defaultMode')" class="field-error">{{ err('defaultMode') }}</span>
          </label>
          <label class="field">
            <span class="label">默认分段符预设</span>
            <select v-model="form.defaultSeparatorPreset" class="select" :disabled="saving" @change="onPresetChange">
              <option v-for="p in options.separatorPresets" :key="p.value" :value="p.value">{{ p.label }}</option>
            </select>
            <span v-if="err('defaultSeparatorPreset')" class="field-error">{{ err('defaultSeparatorPreset') }}</span>
          </label>
        </div>
        <BaseInput
          v-model="form.defaultSeparator"
          label="默认分段符（自定义预设时必填；按段落可留空行）"
          placeholder="如：\n\n"
          :error="err('defaultSeparator')"
          :disabled="saving || form.defaultSeparatorPreset !== 'CUSTOM'"
        />
        <div class="grid-3">
          <BaseInput v-model="form.defaultChunkSize" label="默认每段最大字数" placeholder="128" :error="err('defaultChunkSize')" :disabled="saving" />
          <BaseInput v-model="form.defaultOverlap" label="默认相邻段重叠字数" placeholder="0" :error="err('defaultOverlap')" :disabled="saving" />
          <BaseInput v-model="form.defaultParentSize" label="默认父段最大字数（模板兜底，固定参数）" placeholder="512" :error="err('defaultParentSize')" :disabled="saving" />
        </div>
      </section>

      <section class="section">
        <h4>清洗策略绑定</h4>
        <p class="hint">
          模板绑定的清洗策略会在上传文档时作为实际清洗口径；选择「自定义策略库」时绑定「知识加工 → 清洗策略」中的策略，
          运行详情会展示策略库名称/步骤摘要；绑定策略被停用或删除时运行时回退标准清洗并提示。
        </p>
        <label class="field">
          <span class="label">清洗策略</span>
          <select v-model="form.cleanStrategy" class="select" :disabled="saving">
            <option v-for="s in cleanStrategyOptions" :key="s.value" :value="s.value">
              {{ s.label }}（{{ s.value }}）
            </option>
          </select>
          <span v-if="cleanDesc" class="field-note">{{ cleanDesc }}</span>
          <span v-if="err('cleanStrategy')" class="field-error">{{ err('cleanStrategy') }}</span>
        </label>

        <template v-if="form.cleanStrategy === 'STRATEGY'">
          <div class="field">
            <span class="label">策略库策略</span>
            <div class="inline-row">
              <select v-model="form.cleanStrategyId" class="select" :disabled="saving || !options.cleanLibrary.length">
                <option :value="null" disabled>请选择清洗策略</option>
                <option
                  v-for="s in options.cleanLibrary"
                  :key="s.id"
                  :value="s.id"
                  :disabled="s.status !== 'ACTIVE' && s.id !== form.cleanStrategyId"
                >
                  {{ s.name }}{{ s.status === 'ACTIVE' ? '' : '（已停用）' }} · {{ s.stepSummary || '暂无步骤摘要' }}
                </option>
              </select>
              <BaseButton :disabled="saving" @click="gotoCleanLibrary">前往策略库</BaseButton>
            </div>
            <p v-if="!options.cleanLibrary.length" class="field-note">
              策略库暂无可选策略或加载失败；请先到「知识加工 → 清洗策略」创建/启用，或切换回内置清洗口径。
            </p>
            <p v-else-if="selectedCleanLibrary" class="field-note">
              步骤摘要：{{ selectedCleanLibrary.stepSummary || '暂无步骤摘要' }}
              <template v-if="selectedCleanLibrary.revision !== null"> · 修订 r{{ selectedCleanLibrary.revision }}</template>
            </p>
            <p v-if="selectedCleanDisabled" class="warn-line" role="status">
              当前绑定的策略「{{ selectedCleanLibrary?.name }}」已停用，运行时会回退 STANDARD 标准清洗；请重新选择启用策略或切换回内置口径。
            </p>
            <span v-if="err('cleanStrategyId')" class="field-error">{{ err('cleanStrategyId') }}</span>
          </div>
        </template>

        <template v-if="form.cleanStrategy === 'CUSTOM'">
          <div class="field">
            <span class="label">自定义替换规则（正则 → 替换为）</span>
            <div v-for="(rule, idx) in form.cleanCustomRules" :key="idx" class="rule-row">
              <input v-model="rule.pattern" class="input" placeholder="正则表达式，如：\\s+" :disabled="saving" />
              <input v-model="rule.replacement" class="input" placeholder="替换为（可空）" :disabled="saving" />
              <label class="rule-regex">
                <input v-model="rule.isRegex" type="checkbox" :disabled="saving" /> 正则
              </label>
              <BaseButton :disabled="saving" @click="removeCleanRule(idx)">删除</BaseButton>
            </div>
            <div class="inline-row">
              <BaseButton :disabled="saving" @click="addCleanRule">＋ 添加规则</BaseButton>
            </div>
            <span class="field-note">替换规则按顺序作用于清洗文本；取消勾选「正则」时按普通文本匹配。</span>
            <span v-if="err('cleanCustomRules')" class="field-error">{{ err('cleanCustomRules') }}</span>
          </div>
          <label class="field">
            <span class="label">排除行模式（逗号分隔的正则，命中行将被删除）</span>
            <input
              v-model="form.cleanExcludePatterns"
              class="input"
              placeholder="例如：^目录$,^附录"
              :disabled="saving"
            />
            <span v-if="err('cleanExcludePatterns')" class="field-error">{{ err('cleanExcludePatterns') }}</span>
          </label>
        </template>
      </section>

      <section class="section">
        <h4>参数边界（LLM 决策收敛范围）</h4>
        <div class="grid-3">
          <BaseInput v-model="form.chunkSizeMin" label="每段最小字数" placeholder="32" :error="err('chunkSizeMin')" :disabled="saving" />
          <BaseInput v-model="form.chunkSizeMax" label="每段最大字数上限" placeholder="4096" :error="err('chunkSizeMax')" :disabled="saving" />
          <BaseInput v-model="form.overlapMaxPercent" label="重叠上限比例（%）" placeholder="50" :error="err('overlapMaxPercent')" :disabled="saving" />
          <BaseInput v-model="form.parentSizeMin" label="父段最小字数" placeholder="32" :error="err('parentSizeMin')" :disabled="saving" />
          <BaseInput v-model="form.parentSizeMax" label="父段最大字数上限" placeholder="32768" :error="err('parentSizeMax')" :disabled="saving" />
          <BaseInput v-model="form.separatorMaxLength" label="分段符最大长度（字符）" placeholder="8" :error="err('separatorMaxLength')" :disabled="saving" />
        </div>
      </section>

      <section class="section">
        <h4>LLM 失败回退策略</h4>
        <label class="field">
          <select v-model="form.llmFailurePolicy" class="select" :disabled="saving">
            <option v-for="p in options.failurePolicies" :key="p.value" :value="p.value">{{ p.label }}（{{ p.value }}）</option>
          </select>
          <span class="field-note">
            {{ options.failurePolicies.find((p) => p.value === form.llmFailurePolicy)?.desc ?? '' }}
          </span>
          <span v-if="err('llmFailurePolicy')" class="field-error">{{ err('llmFailurePolicy') }}</span>
        </label>
      </section>

      <p v-if="error" class="err" role="alert">{{ error }}</p>
    </form>
    <template #footer>
      <BaseButton :disabled="saving" @click="open = false">取消</BaseButton>
      <BaseButton type="primary" :loading="saving" @click="save">{{ editing ? '保存模板' : '创建模板' }}</BaseButton>
    </template>
  </BaseDrawer>
</template>

<style scoped>
.form { display: flex; flex-direction: column; gap: 16px; }
.hint { margin: 0; color: var(--txt-3); font-size: 11.5px; line-height: 1.65; }
.section {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}
.section:first-of-type { padding-top: 0; border-top: none; }
.section h4 {
  margin: 0;
  font-size: 12.5px;
  font-weight: 620;
  color: var(--txt-2);
  letter-spacing: 0.02em;
}
.grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; align-items: start; }
.grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px 16px; align-items: start; }
.switch-field { display: flex; flex-direction: column; gap: 6px; padding-top: 2px; }
.label { font-size: 10.5px; letter-spacing: 0.04em; color: var(--txt-3); }
.field { display: flex; flex-direction: column; gap: 5px; }
.select,
.textarea {
  width: 100%;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  box-shadow: inset 0 1px 1px rgba(0, 0, 0, 0.18);
  color: var(--txt);
  font-size: 12.5px;
  padding: 0 11px;
  outline: none;
}
.select { height: 34px; }
.textarea { padding: 8px 11px; line-height: 1.55; resize: vertical; font-family: inherit; }
.select:focus,
.textarea:focus,
.input:focus { border-color: var(--line-hi); }
.select:disabled,
.textarea:disabled,
.input:disabled { opacity: 0.6; cursor: not-allowed; }
.input {
  width: 100%;
  height: 34px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  box-shadow: inset 1px 1px 1px rgba(0, 0, 0, 0.18);
  color: var(--txt);
  font-size: 12.5px;
  padding: 0 11px;
  outline: none;
}
.inline-row { display: flex; align-items: center; gap: 8px; }
.inline-row .select { flex: 1; min-width: 0; }
.rule-row { display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr) auto auto; gap: 8px; align-items: center; }
.rule-regex { display: flex; align-items: center; gap: 4px; color: var(--txt-2); font-size: 11.5px; white-space: nowrap; }
.warn-line { margin: 0; color: var(--warn, #e3bd78); font-size: 11.5px; line-height: 1.55; }
.field-note { color: var(--txt-3); font-size: 11px; line-height: 1.5; }
.field-error { color: var(--sev); font-size: 11px; line-height: 1.45; }
.err { margin: 0; color: var(--sev); font-size: 12px; line-height: 1.5; }
@media (max-width: 720px) {
  .grid-2, .grid-3 { grid-template-columns: 1fr; }
}
</style>
