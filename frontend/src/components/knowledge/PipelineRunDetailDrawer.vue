<script setup lang="ts">
/* 知识流水线运行详情：阶段进度/错误、LLM 决策结果、分发明细（只读预览）与重试/重新规划操作。 */
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import PipelineDecisionPanel from '@/components/knowledge/PipelineDecisionPanel.vue'
import {
  fetchDocumentChunkConfig,
  fetchDocumentChunkGroups,
  fetchDocumentCleanConfig,
  fetchDocumentCleanResult,
} from '@/api/endpoints'
import type { ChunkConfigDetailDto, KnowledgeChunkGroupPageDto } from '@/api/types'
import type { DocumentCleanConfigDto } from '@/api/endpoints'
import {
  buildCleanView,
  buildDecisionView,
  buildRunCleanView,
  formatDuration,
  formatTime,
  isRunActive,
  modeAdjustmentWarning,
  modeLabel,
  pipelineStageItems,
  runDocumentTitle,
  runIdOf,
  runStatusText,
  runStatusTone,
  type PipelineCleanLibraryItem,
  type PipelineStageItem,
} from '@/utils/knowledgePipeline'

const open = defineModel<boolean>('open', { default: false })

const props = defineProps<{
  run: Record<string, unknown> | null
  canManage?: boolean
  actionBusy?: '' | 'retry' | 'replan'
  cleanLibrary?: PipelineCleanLibraryItem[]
}>()

const emit = defineEmits<{ retry: [run: Record<string, unknown>]; replan: [run: Record<string, unknown>]; refresh: [] }>()

const router = useRouter()
const tab = ref<'decision' | 'chunks'>('decision')
const chunkLoading = ref(false)
const chunkError = ref('')
const chunkPage = ref<KnowledgeChunkGroupPageDto | null>(null)
const chunkKeyword = ref('')
const chunkPageNo = ref(1)
const chunkSize = 5
let chunkReqVersion = 0
const chunkConfig = ref<ChunkConfigDetailDto | null>(null)

const run = computed(() => props.run ?? {})
const docVersionId = computed(() => {
  const n = Number(run.value.docVersionId ?? run.value.doc_version_id ?? 0)
  return Number.isFinite(n) && n > 0 ? n : 0
})
const documentId = computed(() => {
  const n = Number(run.value.documentId ?? run.value.document_id ?? 0)
  return Number.isFinite(n) && n > 0 ? n : 0
})
const rid = computed(() => runIdOf(run.value))
const status = computed(() => String(run.value.status ?? '').toUpperCase())
const active = computed(() => isRunActive(run.value))
const stages = computed<PipelineStageItem[]>(() => pipelineStageItems(run.value))
const decision = computed(() => buildDecisionView(run.value))
const fetchedClean = ref<DocumentCleanConfigDto | null>(null)
const cleanLoading = ref(false)
let cleanReqVersion = 0
const runCleanView = computed(() => buildRunCleanView(run.value, props.cleanLibrary ?? []))
const cleanView = computed(() => {
  const fetched = fetchedClean.value
  if (!fetched) return runCleanView.value
  const cfgRaw = fetched.cleanConfig
  const binding = fetched.cleanConfigBinding ?? fetched.clean_config_binding ?? null
  const bindingEffective = String(
    binding?.effectiveStrategy ?? binding?.effective_strategy ?? '',
  ).toUpperCase()
  const cfg = cfgRaw
    ? { ...cfgRaw, stepSummary: cfgRaw.stepSummary || fetched.stepSummary || '' }
    : runCleanView.value.present
      ? {
          strategy: runCleanView.value.strategy,
          strategyId: runCleanView.value.strategyId,
          strategyName: runCleanView.value.strategyName,
          stepSummary: runCleanView.value.stepSummary,
        }
      : bindingEffective
        ? { strategy: bindingEffective }
        : undefined
  return buildCleanView(
    {
      cleanConfig: cfg,
      cleanConfigBinding: fetched.cleanConfigBinding ?? fetched.clean_config_binding ?? null,
      warnings: fetched.warnings ?? [],
      present: Boolean(cfg),
    },
    props.cleanLibrary ?? [],
  )
})
const chunkAdjustmentText = computed(
  () => modeAdjustmentWarning(chunkConfig.value) || modeAdjustmentWarning(chunkConfig.value?.chunkConfig),
)

async function loadRunClean(): Promise<void> {
  const version = ++cleanReqVersion
  fetchedClean.value = null
  if (!docVersionId.value) return
  cleanLoading.value = true
  try {
    // v3：绑定回退读版本 clean-config 的 clean_config_binding；同时合并 clean-result.warnings
    const [cfgRes, resultRes] = await Promise.allSettled([
      fetchDocumentCleanConfig(docVersionId.value),
      fetchDocumentCleanResult(docVersionId.value),
    ])
    if (version !== cleanReqVersion) return
    const cfg = cfgRes.status === 'fulfilled' ? cfgRes.value : null
    const result = resultRes.status === 'fulfilled' ? resultRes.value : null
    const cfgRaw = cfg?.cleanConfig
    const cleanConfig = cfgRaw
      ? { ...cfgRaw, stepSummary: cfgRaw.stepSummary || cfg?.stepSummary || result?.stepSummary || '' }
      : result
        ? {
            strategy: result.strategy,
            strategyId: result.strategyId,
            stepSummary: result.stepSummary,
          }
        : null
    const binding = cfg?.cleanConfigBinding ?? cfg?.clean_config_binding ?? result?.cleanConfigBinding ?? result?.clean_config_binding ?? null
    const warnings = Array.from(
      new Set([
        ...(cfg?.warnings ?? []),
        ...(result?.warnings ?? []),
      ]),
    )
    if (cleanConfig || binding || warnings.length) {
      fetchedClean.value = {
        docVersionId: docVersionId.value,
        status: cfg?.status ?? result?.status ?? null,
        cleanConfig,
        cleanConfigBinding: binding,
        warnings,
      }
    }
  } catch {
    if (version === cleanReqVersion) fetchedClean.value = null
  } finally {
    if (version === cleanReqVersion) cleanLoading.value = false
  }
}
const appliedModeText = computed(() => {
  const mode = decision.value.appliedConfig.mode || decision.value.mode
  if (!mode) return '—'
  return `${modeLabel(mode)}（${mode}）`
})
const title = computed(() => runDocumentTitle(run.value))
const pipelineName = computed(() =>
  String(run.value.pipelineName ?? run.value.pipeline_name ?? (run.value.pipelineId ? `模板 #${run.value.pipelineId}` : '—')),
)
const errorText = computed(() => {
  const parts = [
    String(run.value.errorSummary ?? run.value.error_summary ?? '').trim(),
    String(run.value.errorCode ?? run.value.error_code ?? '').trim(),
  ].filter(Boolean)
  return parts.join(' · ')
})
const canRetry = computed(() => {
  if (!props.canManage) return false
  if (typeof run.value.canRetry === 'boolean') return run.value.canRetry
  if (typeof run.value.can_retry === 'boolean') return run.value.can_retry
  return status.value === 'FAILED' || status.value === 'CANCELED'
})
const canReplan = computed(() => {
  if (!props.canManage) return false
  if (typeof run.value.canReplan === 'boolean') return run.value.canReplan
  if (typeof run.value.can_replan === 'boolean') return run.value.can_replan
  return documentId.value > 0 && !active.value
})

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

async function loadChunks(reset = false): Promise<void> {
  if (!docVersionId.value) return
  if (reset) chunkPageNo.value = 1
  const version = ++chunkReqVersion
  chunkLoading.value = true
  chunkError.value = ''
  try {
    const result = await fetchDocumentChunkGroups(docVersionId.value, {
      page: chunkPageNo.value,
      pageSize: chunkSize,
      keyword: chunkKeyword.value.trim() || undefined,
    })
    if (version !== chunkReqVersion) return
    chunkPage.value = result
  } catch (e) {
    if (version === chunkReqVersion) chunkError.value = message(e, '读取分段明细失败')
  } finally {
    if (version === chunkReqVersion) chunkLoading.value = false
  }
}

async function loadChunkConfig(): Promise<void> {
  if (!docVersionId.value) return
  try {
    chunkConfig.value = await fetchDocumentChunkConfig(docVersionId.value)
  } catch {
    chunkConfig.value = null
  }
}

function openChunks(): void {
  tab.value = 'chunks'
  chunkPage.value = null
  chunkConfig.value = null
  chunkKeyword.value = ''
  chunkPageNo.value = 1
  void loadChunks(true)
  void loadChunkConfig()
}

function prevChunkPage(): void {
  if (chunkPageNo.value <= 1) return
  chunkPageNo.value -= 1
  void loadChunks()
}

function nextChunkPage(): void {
  const total = chunkPage.value?.total ?? 0
  if (chunkPageNo.value * chunkSize >= total) return
  chunkPageNo.value += 1
  void loadChunks()
}

function gotoKnowledge(): void {
  open.value = false
  void router.push('/knowledge')
}

function triggerRetry(): void {
  emit('retry', run.value)
}

function triggerReplan(): void {
  emit('replan', run.value)
}

watch(
  [open, () => props.run],
  ([isOpen], old) => {
    if (!isOpen) {
      cleanReqVersion += 1
      cleanLoading.value = false
      return
    }
    if (!old || !old[0]) {
      tab.value = 'decision'
      chunkPage.value = null
      chunkConfig.value = null
      chunkKeyword.value = ''
      chunkPageNo.value = 1
    }
    void loadRunClean()
    if (isOpen && tab.value === 'chunks') {
      void loadChunks()
    }
  },
)
</script>

<template>
  <BaseDrawer v-model:open="open" :title="`流水线运行 #${rid || '—'} · ${title}`" :width="920">
    <div v-if="run && (rid || documentId)" class="detail">
      <header class="head">
        <div class="head-main">
          <div class="head-title">
            <strong>{{ title }}</strong>
            <StatusTag :tone="runStatusTone(run)" :text="runStatusText(run)" />
            <StatusTag v-if="decision.fallback && status !== 'FALLBACK'" tone="warning" text="已回退机械分段" />
            <StatusTag v-if="decision.modeFallback" tone="warning" :text="`模式回退：${modeLabel(decision.appliedConfig.mode || decision.mode)}`" />
            <StatusTag v-if="cleanView.isFallback" tone="warning" text="清洗策略已回退" />
            <StatusTag v-if="active" tone="warning" text="处理中" />
          </div>
          <div class="meta">
            <span>模板：{{ pipelineName }}</span>
            <span>分段方式：{{ appliedModeText }}</span>
            <span>清洗策略：{{ cleanLoading && !cleanView.present ? '读取中…' : cleanView.displayText }}</span>
            <span>文档 #{{ documentId || '—' }}</span>
            <span>版本 #{{ docVersionId || '—' }}</span>
            <span>模型路由：{{ decision.modelRouteKey || String(run.modelRouteKey ?? run.model_route_key ?? '') || '平台默认对话路由' }}</span>
            <span>耗时：{{ formatDuration(run.startedAt ?? run.started_at, run.finishedAt ?? run.finished_at) }}</span>
            <span>开始：{{ formatTime(run.startedAt ?? run.started_at) }}</span>
            <span v-if="run.finishedAt || run.finished_at">结束：{{ formatTime(run.finishedAt ?? run.finished_at) }}</span>
          </div>
        </div>
      </header>

      <ol class="stage-track" aria-label="流水线阶段">
        <li v-for="(s, idx) in stages" :key="s.key" class="stage" :class="`is-${s.state}`">
          <span class="stage-dot" aria-hidden="true">
            <template v-if="s.state === 'done'">✓</template>
            <template v-else-if="s.state === 'failed'">!</template>
            <template v-else-if="s.state === 'fallback'">↺</template>
            <template v-else-if="s.state === 'active'"><i class="pulse" /></template>
            <template v-else>{{ idx + 1 }}</template>
          </span>
          <span class="stage-label">{{ s.label }}</span>
        </li>
      </ol>

      <p v-if="errorText" class="error-box" role="alert">
        <strong>失败原因</strong>
        <span>{{ errorText }}</span>
      </p>

      <p v-if="cleanView.fallbackWarning" class="clean-warn" role="status">
        <strong>清洗策略回退</strong>
        <span>{{ cleanView.fallbackWarning }}</span>
      </p>

      <nav class="tabs" role="tablist" aria-label="运行详情分区">
        <button
          type="button"
          role="tab"
          :aria-selected="tab === 'decision'"
          :class="{ on: tab === 'decision' }"
          @click="tab = 'decision'"
        >
          LLM 决策结果
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="tab === 'chunks'"
          :class="{ on: tab === 'chunks' }"
          @click="openChunks"
        >
          分发明细
          <template v-if="chunkPage">（{{ chunkPage.total }} 段）</template>
        </button>
        <span class="spacer" />
        <BaseButton v-if="documentId" @click="emit('refresh')">刷新</BaseButton>
      </nav>

      <section v-if="tab === 'decision'" class="pane">
        <PipelineDecisionPanel :decision="decision" :clean="cleanView" />
      </section>

      <section v-else class="pane chunks">
        <div class="chunk-toolbar">
          <dl v-if="chunkConfig" class="cfg">
            <div><dt>当前配置</dt><dd>{{ modeLabel(chunkConfig.chunkConfig.mode) }} · 每段 ≤ {{ chunkConfig.chunkConfig.chunkSize }} 字 · 重叠 {{ chunkConfig.chunkConfig.overlap }}<template v-if="chunkConfig.chunkConfig.mode === 'PARENT_CHILD'"> · 父段 ≤ {{ chunkConfig.chunkConfig.parentSize }} 字（仅记录）</template></dd></div>
            <div><dt>已落库</dt><dd>{{ chunkConfig.chunkTotal }} 段（父段 {{ chunkConfig.parentChunks }} / 子段 {{ chunkConfig.childChunks }}）</dd></div>
          </dl>
          <p style="margin: 6px 0 0; font-size: 11.5px; color: var(--txt-3); line-height: 1.55">
            已知限制：父段参数当前仅校验/记录，切分仍按章节，不按 parent_size 截断。
          </p>
          <p v-if="chunkAdjustmentText" class="clean-warn" role="status">
            <strong>分段模式回退</strong>
            <span>{{ chunkAdjustmentText }}</span>
          </p>
          <div class="chunk-search">
            <input
              v-model="chunkKeyword"
              class="input"
              type="text"
              placeholder="搜索分段内容"
              aria-label="搜索分段内容"
              @keyup.enter="loadChunks(true)"
            />
            <BaseButton :loading="chunkLoading" @click="loadChunks(true)">搜索</BaseButton>
            <BaseButton @click="gotoKnowledge">前往知识库文档重切</BaseButton>
          </div>
        </div>

        <ErrorState v-if="chunkError" :text="chunkError" @retry="loadChunks()" />
        <p v-else-if="chunkLoading && !chunkPage" class="hint">读取分段明细中…</p>
        <p v-else-if="chunkPage && !chunkPage.groups.length" class="hint">暂无分段：文档可能仍在解析/切分中，或尚未落库。</p>
        <template v-else-if="chunkPage">
          <article v-for="g in chunkPage.groups" :key="g.chunkId" class="chunk-group">
            <header class="chunk-head">
              <span class="chunk-kind">父段</span>
              <span class="mono">#{{ g.seq }}</span>
              <span v-if="g.sectionPath" class="chunk-path">{{ g.sectionPath }}</span>
              <span class="chunk-meta">{{ g.chars }} 字 · {{ g.childTotal }} 个子段</span>
            </header>
            <p class="chunk-text">{{ g.content.length > 600 ? `${g.content.slice(0, 600)}…` : g.content }}</p>
            <div v-if="g.children.length" class="chunk-children">
              <div v-for="c in g.children" :key="c.chunkId" class="chunk-item">
                <header>
                  <span>子段 #{{ c.seq }}</span>
                  <span>{{ c.chars }} 字</span>
                </header>
                <p>{{ c.content.length > 400 ? `${c.content.slice(0, 400)}…` : c.content }}</p>
              </div>
            </div>
          </article>
          <div class="pager">
            <span class="hint">共 {{ chunkPage.total }} 段 · 第 {{ chunkPage.page }} / {{ Math.max(1, Math.ceil(chunkPage.total / chunkSize)) }} 页</span>
            <BaseButton :disabled="chunkLoading || chunkPageNo <= 1" @click="prevChunkPage">上一页</BaseButton>
            <BaseButton :disabled="chunkLoading || chunkPageNo * chunkSize >= chunkPage.total" @click="nextChunkPage">下一页</BaseButton>
          </div>
        </template>
        <p v-else-if="!docVersionId" class="hint">该运行尚未关联文档版本，暂无分发明细。</p>
      </section>
    </div>
    <p v-else class="hint">未找到该运行记录。</p>

    <template #footer>
      <BaseButton @click="open = false">关闭</BaseButton>
      <BaseButton v-if="canReplan" :loading="actionBusy === 'replan'" :disabled="!!actionBusy" @click="triggerReplan">重新规划</BaseButton>
      <BaseButton v-if="canRetry" type="primary" :loading="actionBusy === 'retry'" :disabled="!!actionBusy" @click="triggerRetry">重试</BaseButton>
    </template>
  </BaseDrawer>
</template>

<style scoped>
.detail { display: flex; flex-direction: column; gap: 16px; }
.head-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.head-title strong { font-size: 14px; font-weight: 620; color: var(--txt-strong, var(--txt)); }
.meta {
  margin-top: 8px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.6;
}
.stage-track {
  list-style: none;
  margin: 0;
  padding: 12px 14px;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 4px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: rgba(0, 0, 0, 0.16);
  overflow-x: auto;
}
.stage { display: flex; flex-direction: column; align-items: center; gap: 5px; flex: 1; min-width: 58px; position: relative; }
.stage:not(:last-child)::after {
  content: '';
  position: absolute;
  top: 10px;
  left: calc(50% + 14px);
  right: calc(-50% + 14px);
  height: 1px;
  background: var(--line);
}
.stage-dot {
  width: 21px;
  height: 21px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  font-size: 10.5px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  color: var(--txt-3);
  position: relative;
  z-index: 1;
}
.stage-label { font-size: 10.5px; color: var(--txt-3); white-space: nowrap; }
.stage.is-done .stage-dot { border-color: color-mix(in srgb, var(--ok, #69c08b) 55%, var(--line)); color: var(--ok, #69c08b); background: color-mix(in srgb, var(--ok, #69c08b) 12%, rgba(0, 0, 0, 0.22)); }
.stage.is-done .stage-label { color: var(--txt-2); }
.stage.is-active .stage-dot { border-color: color-mix(in srgb, var(--accent, #6ea8ff) 65%, var(--line)); color: var(--accent, #6ea8ff); }
.stage.is-active .stage-label { color: var(--txt); }
.stage.is-failed .stage-dot { border-color: color-mix(in srgb, var(--sev, #e06c75) 65%, var(--line)); color: var(--sev, #e06c75); background: color-mix(in srgb, var(--sev, #e06c75) 12%, rgba(0, 0, 0, 0.22)); }
.stage.is-failed .stage-label { color: var(--sev, #e06c75); }
.stage.is-fallback .stage-dot { border-color: color-mix(in srgb, var(--warn, #e3bd78) 65%, var(--line)); color: var(--warn, #e3bd78); background: color-mix(in srgb, var(--warn, #e3bd78) 12%, rgba(0, 0, 0, 0.22)); }
.stage.is-fallback .stage-label { color: var(--warn, #e3bd78); }
.pulse { width: 7px; height: 7px; border-radius: 50%; background: currentColor; animation: pulse 1.2s ease-in-out infinite; }
@keyframes pulse { 0%, 100% { opacity: 0.35; transform: scale(0.85); } 50% { opacity: 1; transform: scale(1.05); } }
.error-box {
  margin: 0;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid color-mix(in srgb, var(--sev, #e06c75) 45%, var(--line));
  background: color-mix(in srgb, var(--sev, #e06c75) 9%, transparent);
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--txt-2);
}
.error-box strong { color: var(--sev, #e06c75); font-weight: 620; }
.clean-warn {
  margin: 0;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px solid color-mix(in srgb, var(--warn, #e3bd78) 45%, var(--line));
  background: color-mix(in srgb, var(--warn, #e3bd78) 9%, transparent);
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--txt-2);
}
.clean-warn strong { color: var(--warn, #e3bd78); font-weight: 620; }
.tabs { display: flex; align-items: center; gap: 6px; border-bottom: 1px solid var(--line); padding-bottom: 8px; }
.tabs button {
  border: 1px solid var(--line);
  background: transparent;
  color: var(--txt-2);
  border-radius: 8px;
  padding: 5px 11px;
  font-size: 12px;
  cursor: pointer;
}
.tabs button.on { color: var(--txt); border-color: var(--line-hi); background: var(--raised, rgba(255, 255, 255, 0.05)); }
.spacer { flex: 1; }
.pane { min-height: 120px; }
.chunks { display: flex; flex-direction: column; gap: 12px; }
.chunk-toolbar { display: flex; flex-direction: column; gap: 10px; }
.cfg {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 6px 20px;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.16);
  font-size: 11.5px;
  color: var(--txt-2);
}
.cfg div { display: flex; gap: 8px; }
.cfg dt { color: var(--txt-3); margin: 0; }
.cfg dd { margin: 0; }
.chunk-search { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.input {
  flex: 1;
  min-width: 180px;
  height: 32px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  color: var(--txt);
  font-size: 12px;
  padding: 0 10px;
  outline: none;
}
.input:focus { border-color: var(--line-hi); }
.chunk-group {
  border: 1px solid var(--line);
  border-radius: 11px;
  padding: 10px 12px;
  background: rgba(0, 0, 0, 0.12);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.chunk-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 11.5px; color: var(--txt-2); }
.chunk-kind { font-weight: 620; color: var(--txt); }
.chunk-path { color: var(--txt-3); }
.chunk-meta { color: var(--txt-3); margin-left: auto; }
.chunk-text { margin: 0; font-size: 12px; line-height: 1.65; color: var(--txt-2); white-space: pre-wrap; word-break: break-word; }
.chunk-children { display: flex; flex-direction: column; gap: 6px; padding-left: 12px; border-left: 2px solid var(--line); }
.chunk-item { display: flex; flex-direction: column; gap: 3px; }
.chunk-item header { display: flex; justify-content: space-between; gap: 8px; font-size: 11px; color: var(--txt-3); }
.chunk-item p { margin: 0; font-size: 11.5px; line-height: 1.6; color: var(--txt-2); white-space: pre-wrap; word-break: break-word; }
.pager { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.hint { margin: 0; color: var(--txt-3); font-size: 11.5px; line-height: 1.6; }
</style>
