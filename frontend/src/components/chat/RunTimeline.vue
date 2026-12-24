<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { label, type Stage, type Timeline } from '@/stores/runTimeline'
import ToolLine from './ToolLine.vue'
const props = defineProps<{ run: Timeline; connection?: string; canceling?: boolean }>()
const now = ref(Date.now())
watch(() => props.run.status, (status, _, cleanup) => {
  if (status !== 'running') return
  const timer = window.setInterval(() => { now.value = Date.now() }, 1000)
  cleanup(() => window.clearInterval(timer))
}, { immediate: true })
const running = computed(() => props.run.status === 'running')
const nodes = computed(() => props.run.stages)
const details = computed(() => Boolean(nodes.value.length || props.run.tools?.length))
const issue = (s: {status:string}) => ['FAILED','DEGRADED','INTERRUPTED','DENIED','TIMEOUT'].includes(s.status)
const partial = computed(() => nodes.value.some(s => issue(s) || s.channels.some(issue) || s.tools?.some(issue)) || props.run.tools?.some(issue))
const heading = computed(() => ['普通问答','知识问答',''].includes(props.run.task) ? '执行过程' : props.run.task + '执行过程')
const spent = computed(() => props.run.duration ?? (props.run.end != null ? props.run.end - props.run.start : now.value - (props.run.localStart ?? props.run.start)))
const state = computed(() => {
  if (props.run.status === 'failed') return '执行失败'
  if (props.run.status === 'canceled') return '已停止'
  if (!running.value) return partial.value ? '部分步骤异常' : ''
  if (props.connection === 'offline') return '连接中断'
  if (props.connection === 'retrying') return '正在重连'
  if (props.canceling) return '正在停止'
  const current = nodes.value.find(s => s.status === 'RUNNING' && !s.skipped)
  // Item69：文件生成进行中即使已有前置引导文字，也优先展示“生成文件”阶段进度。
  if (current?.node_id === 'artifact_generate') return label(current)
  if (props.run.answered) return '正在回答'
  if (current) return label(current)
  return spent.value >= 30000 ? '仍在等待分析结果' : '等待响应'
})
function elapsed(ms: number) {
  return ms > 0 && ms < 1000 ? `${Math.round(ms)} ms` : `${(Math.max(0, ms) / 1000).toFixed(1)} s`
}
function duration(s: Stage) {
  if (s.duration_ms != null) return elapsed(s.duration_ms)
  return s.status === 'RUNNING' ? elapsed(now.value - s.start) : ''
}
const notes: Record<string,string> = { FAILED:'失败', INTERRUPTED:'已中断', DEGRADED:'已降级', RUNNING:'进行中', SKIPPED:'已跳过', CANCELED:'已停止', OK:'成功', SUCCESS:'成功', SUCCEEDED:'成功' }
function toggle() {
  if (!details.value) return
  props.run.manual = true
  props.run.expanded = !props.run.expanded
}
</script>
<template>
  <section v-if="details || running || run.status==='failed'" class="timeline" aria-label="执行过程">
    <component :is="details ? 'button' : 'div'" class="overview" :aria-expanded="details ? run.expanded : undefined" @click="toggle">
      <svg class="layers" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5"/></svg>
      <strong>{{heading}}</strong>
      <span class="state" :class="{bad:run.status==='failed',warn:partial && !running}">
        <i v-if="running" class="spin"/><i v-else-if="run.status==='completed' && !partial" class="check" aria-label="成功" />
        {{state}} <time aria-live="off">{{ running ? '已等待' : '耗时' }} {{elapsed(spent)}}</time>
      </span>
      <svg v-if="details" class="chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
    </component>
    <Transition name="reveal">
      <div v-if="details && run.expanded" class="steps">
        <div v-for="s in nodes" :key="`${s.node_id}-${s.attempt}`" class="step">
          <i :class="s.skipped ? 'skip' : s.status==='RUNNING' ? 'spin' : notes[s.status]==='成功' ? 'check' : issue(s) ? 'bad' : 'skip'">{{ !s.skipped && issue(s) ? '!' : '' }}</i>
          <b>{{label(s)}}<template v-if="s.attempt>1"> · 第 {{s.attempt}} 次</template></b>
          <div class="summary">
            <span v-if="s.skipped || !s.channels.length || issue(s)">{{s.skipped ? '已跳过' : notes[s.status] ?? '状态未知'}}</span>
            <span v-for="c in s.channels" :key="c.key" :class="{bad:issue(c)}">{{label(c)}} {{notes[c.status]}} <template v-if="c.count!=null">{{c.count}} 条</template></span>
          </div>
          <time>{{duration(s)}}</time>
          <details v-if="s.tools?.length"><summary>工具调用 · {{s.tools.length}}</summary><ToolLine v-for="(tool,i) in s.tools" :key="i" :tool="tool" /></details>
        </div>
        <details v-if="run.tools?.length"><summary>工具调用 · {{run.tools.length}}</summary><ToolLine v-for="(tool,i) in run.tools" :key="i" :tool="tool" /></details>
      </div>
    </Transition>
  </section>
</template>
<style scoped>
.timeline{container:execution / inline-size;border:1px solid var(--line);border-radius:14px;background:var(--surface);font-size:14px;min-width:0;overflow:hidden}
.overview{display:flex;align-items:center;gap:9px;padding:8px 14px;min-height:44px;width:100%;background:var(--surface-muted);border:0;color:var(--text);font:inherit;text-align:left}
button.overview,summary{cursor:pointer}button.overview:focus-visible{outline:2px solid var(--focus);outline-offset:-2px}.layers{color:var(--brand)}strong,b{font-weight:600}.state{display:flex;align-items:center;gap:6px;margin-left:auto;color:var(--text-secondary);font-size:13px;flex-wrap:wrap}.chevron{transition:transform .18s}[aria-expanded=true] .chevron{transform:rotate(180deg)}
.steps{padding:10px 16px;border-top:1px solid var(--line)}.step{display:grid;position:relative;grid-template-columns:16px minmax(7em,auto) 1fr auto;gap:4px 12px;align-items:center;min-height:32px;padding:5px 0;line-height:22px}
.step:not(:last-child)::before{content:'';position:absolute;top:16px;bottom:-16px;left:7px;width:1px;background:var(--line-strong)}
.summary,details,time{font-size:13px;color:var(--text-secondary)}.summary{display:flex;flex-wrap:wrap;gap:4px 10px;overflow-wrap:anywhere}details{grid-column:2/-1}time{font-variant-numeric:tabular-nums;white-space:nowrap;font-size:12px}
i{position:relative;display:grid;place-items:center;width:16px;height:16px;border-radius:50%;background:var(--surface);font:600 12px/1 var(--font-ui)}.skip{border:1px solid var(--line-strong)}.bad{color:var(--danger)}i.bad{border:1px solid currentColor}.warn:not(.bad){color:var(--warning)}.check{background:var(--success)}.check::after{content:'';width:4px;height:8px;border:solid white;border-width:0 2px 2px 0;transform:translateY(-1px) rotate(45deg)}.spin{border:2px solid var(--brand-soft);border-top-color:var(--brand);animation:rotate 1.2s linear infinite}
@keyframes rotate{to{transform:rotate(360deg)}}.reveal-enter-active,.reveal-leave-active{transition:opacity .18s}.reveal-enter-from,.reveal-leave-to{opacity:0}
@container execution (max-width:490px){.step{grid-template-columns:16px 1fr auto}.summary{grid-column:2/-1;grid-row:2}.step time{grid-column:3;grid-row:1}.step i{align-self:start;margin-top:3px}.overview{flex-wrap:wrap;gap:6px}.state{font-size:12px}}
@media(prefers-reduced-motion:reduce){.spin{animation:none}.reveal-enter-active,.reveal-leave-active,.chevron{transition:none}}
</style>
