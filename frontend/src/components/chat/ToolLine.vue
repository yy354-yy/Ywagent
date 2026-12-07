<script setup lang="ts">
/* 工具调用：默认只给业务可读的一行（做了什么 + 结果），
 * 展开后才出现工具标识、状态、耗时与返回摘要，避免像 API 调试面板。 */
import { computed, ref } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import type { ToolRun } from '@/api/types'
import { TOOL_STATUS_LABELS, labelOf } from '@/utils/labels'

const props = defineProps<{ tool: ToolRun }>()
const open = ref(false)

/** 常见只读工具 → 值班语（未知工具保留原标识，并给出中性描述） */
const TOOL_ACTIONS: Record<string, string> = {
  'datasource.list_tables': '查询数据库表结构',
  'datasource.describe_table': '读取表字段定义',
  'datasource.query': '执行只读数据查询',
  'datasource.preview': '预览数据源样例',
  'knowledge.search': '检索知识库',
  'knowledge.get_chunk': '读取知识片段',
  'knowledge.list_sets': '列出可用知识库',
  'sql.query': '执行只读 SQL',
  'assets.search': '查询资产清单',
  'assets.get': '读取资产详情',
  'incidents.list': '查询事件列表',
  'incidents.get': '读取事件详情',
  'metrics.query': '查询运行指标',
  'tickets.list': '查询工单',
  'graph.query': '查询图谱关系',
  'graph.neighbors': '查询关联节点',
}

const action = computed(() => TOOL_ACTIONS[props.tool.tool_name] ?? '调用工具')
const statusTone = computed(() => {
  const s = (props.tool.status || '').toUpperCase()
  if (s === 'FAILED' || s === 'DENIED' || s === 'TIMEOUT') return 'bad'
  if (s === 'RUNNING') return 'run'
  return 'ok'
})
const statusText = computed(() => labelOf(TOOL_STATUS_LABELS, props.tool.status))

function fmt(ms: number): string {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}
</script>

<template>
  <div class="tool fade-in" :class="{ 'is-open': open }">
    <button
      type="button"
      class="tool-row focusable"
      :aria-expanded="open"
      :title="open ? '收起执行详情' : '查看执行详情'"
      @click="open = !open"
    >
      <span class="tool-ico" :class="statusTone">
        <AppIcon :name="statusTone === 'bad' ? 'alert' : statusTone === 'run' ? 'activity' : 'check'" :size="12" />
      </span>
      <span class="tool-action">{{ action }}</span>
      <span class="tool-st" :class="statusTone"><i />{{ statusText }}</span>
      <span class="tool-ms mono">{{ fmt(props.tool.duration_ms) }}</span>
      <AppIcon class="tool-chev" name="chevronDown" :size="11" />
    </button>

    <div v-if="open" class="tool-detail">
      <dl class="td-grid">
        <dt>工具标识</dt>
        <dd class="mono">{{ props.tool.tool_name }}</dd>
        <dt>执行状态</dt>
        <dd>{{ statusText }}</dd>
        <dt>执行耗时</dt>
        <dd class="mono">{{ fmt(props.tool.duration_ms) }}</dd>
      </dl>
      <div class="td-summary">
        <span class="td-label">返回摘要</span>
        <p v-if="props.tool.summary">{{ props.tool.summary }}</p>
        <p v-else class="muted">本次工具没有返回摘要。</p>
      </div>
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
  height: 30px;
  padding: 0 10px 0 6px;
  border-radius: 10px;
  border: 1px solid rgba(187, 188, 203, 0.1);
  background:
    linear-gradient(150deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0.012));
  color: var(--txt-2);
  font-size: 11.5px;
  text-align: left;
  transition: border-color 0.25s ease, background 0.25s ease;
}
.tool-row:hover {
  border-color: rgba(187, 188, 203, 0.2);
  background: rgba(255, 255, 255, 0.05);
}
.tool.is-open .tool-row {
  border-color: rgba(145, 168, 204, 0.28);
  background: rgba(145, 168, 204, 0.06);
}
.tool-ico {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: rgba(122, 205, 176, 0.08);
  color: var(--ok);
}
.tool-ico.run {
  background: rgba(213, 168, 102, 0.1);
  color: var(--warn);
}
.tool-ico.bad {
  background: rgba(229, 134, 127, 0.1);
  color: var(--sev);
}
.tool-action {
  color: var(--txt);
  font-size: 11.5px;
  font-weight: 550;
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
  transition: transform 0.25s var(--ease-premium);
}
.tool.is-open .tool-chev {
  transform: rotate(180deg);
}
.tool-detail {
  margin: 7px 0 0 10px;
  padding: 11px 13px;
  max-width: 620px;
  border-radius: 11px;
  border: 1px solid rgba(187, 188, 203, 0.1);
  border-left: 2px solid rgba(145, 168, 204, 0.4);
  background: rgba(8, 12, 18, 0.55);
  animation: detail-in 0.25s var(--ease-premium) both;
}
@keyframes detail-in {
  from {
    opacity: 0;
    transform: translateY(-3px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}
.td-grid {
  display: grid;
  grid-template-columns: 68px minmax(0, 1fr);
  row-gap: 5px;
  column-gap: 12px;
}
.td-grid dt {
  font-size: 10.5px;
  color: var(--txt-3);
}
.td-grid dd {
  margin: 0;
  font-size: 11.5px;
  color: var(--txt-2);
  word-break: break-all;
}
.td-summary {
  margin-top: 9px;
  padding-top: 8px;
  border-top: 1px solid rgba(187, 188, 203, 0.08);
}
.td-label {
  font-size: 10px;
  letter-spacing: 0.08em;
  color: var(--txt-3);
}
.td-summary p {
  margin-top: 4px;
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--txt-2);
  white-space: pre-wrap;
  word-break: break-word;
}
.td-summary .muted {
  color: var(--txt-3);
}
</style>
