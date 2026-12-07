<script setup lang="ts">
/* 运行详情抽屉：节点 / 工具调用 / 证据（事实卡 + 引用）
 * 运行中每 2s 轮询刷新；打开时先取一次；支持手动刷新。
 * 后端返回 snake_case，本组件按原始字段消费（fetchRunDetails raw=true）。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { fetchRunDetails } from '@/api/endpoints'
import type { RunDetails } from '@/api/types'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import { COMPLETENESS_LABELS, TOOL_STATUS_LABELS, VERDICT_STATUS_LABELS, labelOf } from '@/utils/labels'

const open = defineModel<boolean>('open', { default: false })
const props = defineProps<{ runId: string | null }>()

const details = ref<RunDetails | null>(null)
const loading = ref(false)
const error = ref('')
let timer: number | undefined
let loadSeq = 0

const STATUS_TEXT: Record<string, string> = {
  RUNNING: '运行中',
  SUCCEEDED: '已完成',
  FAILED: '失败',
  CANCELED: '已取消',
  INTERRUPTED: '已中断',
  PENDING: '排队中',
}

const statusText = computed(() => (details.value ? STATUS_TEXT[details.value.status] ?? details.value.status : ''))
const tone = computed(() => {
  const s = details.value?.status
  if (s === 'FAILED' || s === 'INTERRUPTED') return 'err'
  if (s === 'CANCELED') return 'warn'
  if (s === 'RUNNING') return 'run'
  return 'ok'
})

async function load(silent = false) {
  if (!props.runId || loading.value) return
  const seq = ++loadSeq
  const runId = props.runId
  if (!silent) loading.value = true
  try {
    const data = await fetchRunDetails(runId)
    if (seq !== loadSeq) return
    details.value = data
    error.value = ''
  } catch (err) {
    if (seq === loadSeq) error.value = err instanceof Error ? err.message : '无法读取运行详情'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function stopPolling() {
  if (timer !== undefined) {
    window.clearInterval(timer)
    timer = undefined
  }
}

function startPolling() {
  stopPolling()
  timer = window.setInterval(() => {
    if (!open.value) return stopPolling()
    if (details.value?.status === 'RUNNING') void load(true)
  }, 2000)
}

watch(
  [open, () => props.runId],
  ([visible]) => {
    stopPolling()
    loadSeq += 1
    details.value = null
    error.value = ''
    if (!visible || !props.runId) return
    void load().then(startPolling)
  },
  { immediate: true },
)

onUnmounted(() => {
  stopPolling()
  loadSeq += 1
})
</script>

<template>
  <BaseDrawer v-model:open="open" title="运行详情" :width="460">
    <div class="head-row">
      <span v-if="details" class="status" :class="tone"><i />{{ statusText }}</span>
      <span v-if="details" class="rid mono">{{ details.run_id }}</span>
      <button class="refresh focusable" type="button" :disabled="loading" @click="load()">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!details" role="status">正在读取运行详情…</p>
    <div v-else class="run-details">
      <section>
        <h2>节点 <small>{{ details.nodes.length }}</small></h2>
        <p v-if="!details.nodes.length" class="empty">暂无节点记录</p>
        <ul v-else class="rows">
          <li v-for="node in details.nodes" :key="`${node.node_id}-${node.attempt}`">
            <span class="nm mono">{{ node.node_id }}</span>
            <span class="attempt">#{{ node.attempt }}</span>
            <span class="badge" :class="node.status === 'SUCCEEDED' ? 'ok' : node.status === 'FAILED' ? 'err' : 'run'">
              {{ STATUS_TEXT[node.status] ?? node.status }}
            </span>
            <span v-if="node.duration_ms != null" class="ms mono">{{ node.duration_ms }} ms</span>
          </li>
        </ul>
      </section>

      <section>
        <h2>工具调用 <small>{{ details.tools.length }}</small></h2>
        <p v-if="!details.tools.length" class="empty">暂无工具调用</p>
        <ul v-else class="rows">
          <li v-for="(tool, index) in details.tools" :key="index" class="col">
            <div class="line">
              <span class="nm mono">{{ tool.tool_name }}</span>
              <span class="badge" :class="tool.status === 'OK' || tool.status === 'SUCCEEDED' ? 'ok' : 'err'">
                {{ labelOf(TOOL_STATUS_LABELS, tool.status) }}
              </span>
              <span v-if="tool.latency_ms != null" class="ms mono">{{ tool.latency_ms }} ms</span>
            </div>
            <p v-if="tool.summary_text" class="sub">{{ tool.summary_text }}</p>
            <p v-if="tool.error_code" class="sub err-text">错误码 {{ tool.error_code }}</p>
          </li>
        </ul>
      </section>

      <section>
        <h2>证据</h2>
        <div v-if="details.fact_card" class="fact">
          <div class="fact-head">
            <span class="mono">{{ details.fact_card.incident.biz_no }}</span>
            <span>{{ details.fact_card.incident.title ?? '—' }}</span>
          </div>
          <dl class="kv">
            <dt>结论</dt>
            <dd>{{ labelOf(VERDICT_STATUS_LABELS, details.fact_card.root_cause_status.conclusion) }}</dd>
            <dt>证据完整性</dt>
            <dd>{{ labelOf(COMPLETENESS_LABELS, details.fact_card.root_cause_status.evidence_completeness) }}</dd>
            <dt>需人工复核</dt>
            <dd>{{ details.fact_card.root_cause_status.review_required ? '是' : '否' }}</dd>
          </dl>
          <div v-if="details.fact_card.candidates.length" class="cand">
            <p v-for="(c, i) in details.fact_card.candidates" :key="i" class="sub">
              <b class="mono">{{ c.cause_code }}</b>
              <span v-if="c.supporting.length"> · 支持 {{ c.supporting.join('、') }}</span>
              <span v-if="c.missing.length" class="muted"> · 缺失 {{ c.missing.join('、') }}</span>
            </p>
          </div>
        </div>
        <p v-else class="empty">本运行暂无事实卡</p>

        <h3>引用 <small>{{ details.citations.length }}</small></h3>
        <p v-if="!details.citations.length" class="empty">暂无引用</p>
        <ul v-else class="rows">
          <li v-for="(citation, index) in details.citations" :key="citation.chunk_id ?? index" class="col">
            <span class="nm">{{ citation.doc_name || citation.doc_id }}</span>
            <span class="sub">
              版本 {{ citation.version || '—' }}
              <template v-if="citation.chunk_seq"> · 段 {{ citation.chunk_seq }}</template>
              <template v-if="citation.section_path"> · {{ citation.section_path }}</template>
            </span>
          </li>
        </ul>
      </section>
    </div>
  </BaseDrawer>
</template>

<style scoped>
.head-row { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.status { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--txt-2); }
.status i { width: 7px; height: 7px; border-radius: 50%; background: var(--txt-3); }
.status.ok i { background: var(--ok, #4ade80); }
.status.run i { background: var(--acc); }
.status.warn i { background: var(--warn); }
.status.err i { background: var(--sev); }
.rid { font-size: 11px; color: var(--txt-3); overflow: hidden; text-overflow: ellipsis; }
.refresh { margin-left: auto; padding: 3px 10px; border: 1px solid var(--line); border-radius: 6px; background: transparent; color: var(--txt-2); font-size: 12px; cursor: pointer; }
.refresh:hover { border-color: var(--line-hi); color: var(--txt); }
.refresh:disabled { opacity: 0.6; cursor: default; }
.run-details { display: grid; gap: 18px; }
.run-details h2 { font-size: 13px; margin-bottom: 8px; }
.run-details h2 small, .run-details h3 small { color: var(--txt-3); font-weight: 400; margin-left: 4px; }
.run-details h3 { font-size: 12px; color: var(--txt-2); margin: 14px 0 6px; }
.rows { list-style: none; padding: 0; margin: 0; display: grid; gap: 6px; }
.rows li { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--txt-2); overflow-wrap: anywhere; }
.rows li.col { flex-direction: column; align-items: stretch; gap: 3px; }
.rows .line { display: flex; align-items: center; gap: 8px; }
.nm { color: var(--txt); }
.attempt, .ms { color: var(--txt-3); font-size: 11px; }
.badge { font-size: 11px; padding: 1px 6px; border-radius: 4px; border: 1px solid var(--line); color: var(--txt-2); }
.badge.ok { color: var(--ok, #4ade80); border-color: color-mix(in srgb, var(--ok, #4ade80) 40%, transparent); }
.badge.run { color: var(--acc); border-color: var(--acc-12); }
.badge.err { color: var(--sev); border-color: color-mix(in srgb, var(--sev) 40%, transparent); }
.sub { margin: 0; font-size: 12px; color: var(--txt-2); }
.err-text { color: var(--sev); }
.muted { color: var(--txt-3); }
.empty { margin: 0; font-size: 12px; color: var(--txt-3); }
.fact { border-left: 2px solid var(--acc); padding-left: 12px; display: grid; gap: 8px; }
.fact-head { display: flex; gap: 8px; font-size: 12px; color: var(--txt-strong); flex-wrap: wrap; }
.kv { display: grid; grid-template-columns: 84px 1fr; gap: 4px 12px; margin: 0; }
.kv dt { font-size: 12px; color: var(--txt-3); }
.kv dd { font-size: 12px; color: var(--txt-strong); margin: 0; }
</style>
