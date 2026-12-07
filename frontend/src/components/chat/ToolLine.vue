<script setup lang="ts">
/* 工具执行内联一行：图标 + 名称 + 状态 + 耗时，点击展开返回摘要 */
import { computed, ref } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import type { ToolRun } from '@/api/types'
import { TOOL_STATUS_LABELS, labelOf } from '@/utils/labels'

const props = defineProps<{ tool: ToolRun }>()
const open = ref(false)
function fmt(ms: number): string {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}
const statusTone = computed(() => {
  const s = (props.tool.status || '').toUpperCase()
  if (s === 'FAILED' || s === 'DENIED' || s === 'TIMEOUT') return 'bad'
  if (s === 'RUNNING') return 'run'
  return 'ok'
})
</script>

<template>
  <div class="tool fade-in" :class="{ 'is-open': open }">
    <button
      type="button"
      class="tool-row focusable"
      :aria-expanded="open"
      :title="open ? '收起工具返回' : '展开工具返回'"
      @click="open = !open"
    >
      <span class="tool-ico"><AppIcon name="git" :size="13" /></span>
      <span class="tool-kicker">工具</span>
      <span class="tool-name mono">{{ props.tool.tool_name }}</span>
      <span class="tool-st" :class="statusTone"><i />{{ labelOf(TOOL_STATUS_LABELS, props.tool.status) }}</span>
      <span class="tool-ms mono">{{ fmt(props.tool.duration_ms) }}</span>
      <AppIcon class="tool-chev" name="chevronDown" :size="11" />
    </button>
    <div v-if="open" class="tool-detail">
      <p v-if="props.tool.summary">{{ props.tool.summary }}</p>
      <p v-else class="muted">本次工具没有返回摘要。</p>
    </div>
  </div>
</template>

<style scoped>
.tool {
  width: fit-content;
  max-width: 100%;
}
.tool-row {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 28px;
  padding: 0 10px 0 7px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.024);
  color: var(--txt-2);
  font-size: 11.5px;
  text-align: left;
  transition: border-color 0.2s ease, background 0.2s ease;
}
.tool-row:hover {
  border-color: var(--line-strong);
  background: rgba(255, 255, 255, 0.05);
}
.tool.is-open .tool-row {
  border-color: rgba(76, 141, 255, 0.3);
  background: rgba(76, 141, 255, 0.07);
}
.tool-ico {
  display: grid;
  place-items: center;
  width: 19px;
  height: 19px;
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.05);
  color: var(--txt-3);
}
.tool-kicker {
  font-size: 9.5px;
  letter-spacing: 0.1em;
  color: var(--txt-3);
}
.tool-name {
  color: var(--txt);
  font-size: 11px;
}
.tool-st {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 10px;
  color: var(--txt-3);
}
.tool-st i {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--txt-3);
}
.tool-st.ok i {
  background: var(--ok);
}
.tool-st.run i {
  background: var(--warn);
}
.tool-st.bad i {
  background: var(--sev);
}
.tool-ms {
  font-size: 10px;
  color: var(--txt-3);
}
.tool-chev {
  color: var(--txt-3);
  transition: transform 0.22s var(--ease-premium);
}
.tool.is-open .tool-chev {
  transform: rotate(180deg);
}
.tool-detail {
  margin: 6px 0 0 8px;
  padding: 8px 11px;
  border-left: 1px solid var(--line-strong);
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--txt-2);
  white-space: pre-wrap;
  word-break: break-word;
  max-width: 620px;
}
.tool-detail .muted {
  color: var(--txt-3);
}
</style>
