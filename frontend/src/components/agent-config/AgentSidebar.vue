<script setup lang="ts">
/* 智能体配置工作台 · 左栏：对象列表 + 类别导航。
 * 只做展示与意图上报，数据与选中态由页面（AssistantConfigView）持有。 */
import StatusTag from '@/components/ui/StatusTag.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { COMMON_STATUS_LABELS, labelOf } from '@/utils/labels'
import type { AssistantConfigDto } from '@/api/types'

export interface AgentNavSection {
  key: string
  label: string
  icon: string
}

const props = defineProps<{
  configs: AssistantConfigDto[]
  selectedId: number | null
  section: string
  sections: AgentNavSection[]
  loading?: boolean
  error?: string
  /** 详情态隐藏对象列表，只保留类别导航（目录已改为卡片页）。 */
  listVisible?: boolean
}>()

const emit = defineEmits<{
  select: [id: number]
  section: [key: string]
  retry: []
}>()

function tone(status: string): 'ok' | 'warning' | 'neutral' | 'critical' {
  if (status === 'PUBLISHED' || status === 'ACTIVE') return 'ok'
  if (status === 'DISABLED' || status === 'SUPERSEDED') return 'neutral'
  if (status === 'DRAFT' || status === 'READY') return 'warning'
  return 'critical'
}

const ICONS: Record<string, string> = {
  basic: 'M4 4h16v16H4zM8 9h8M8 13h8M8 17h5',
  policy: 'M4 5h16v11H9l-5 4z',
  rules: 'M5 6h14M5 11h14M5 16h9M17 15l2 2 3-4',
  tools: 'M4 7h7M4 12h5M4 17h7M15 5l5 5-3 3-5-5zM12 13l-4 4',
  knowledge: 'M5 4h11a3 3 0 0 1 3 3v13H7a2 2 0 0 1-2-2zM8 8h8M8 12h8',
  releases: 'M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z',
}

function iconPath(key: string): string {
  return ICONS[key] ?? ICONS.basic
}
</script>

<template>
  <aside class="aw-sidebar">
    <template v-if="listVisible !== false">
      <div class="aw-side-head">
        <span>智能体列表</span>
        <em>{{ configs.length }}</em>
      </div>

      <ErrorState v-if="error" :text="error" @retry="emit('retry')" />
      <p v-else-if="loading && !configs.length" class="aw-side-hint">加载中…</p>
      <ul v-else-if="configs.length" class="aw-agent-list">
        <li
          v-for="item in configs"
          :key="item.config_id"
          class="aw-agent-item"
          :class="{ 'is-active': item.config_id === selectedId }"
          role="button"
          tabindex="0"
          @click="emit('select', item.config_id)"
          @keydown.enter="emit('select', item.config_id)"
        >
          <strong>{{ item.name }}</strong>
          <span class="aw-agent-meta">
            <StatusTag :tone="tone(item.status)" :text="labelOf(COMMON_STATUS_LABELS, item.status)" />
            <em>修订 {{ item.revision }}</em>
          </span>
        </li>
      </ul>
      <p v-else class="aw-side-hint">暂无配置，点右上「新建配置」。</p>
    </template>

    <nav class="aw-side-nav" aria-label="配置类别">
      <button
        v-for="item in sections"
        :key="item.key"
        type="button"
        class="aw-nav-item"
        :class="{ 'is-active': item.key === section }"
        @click="emit('section', item.key)"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path :d="iconPath(item.icon)" />
        </svg>
        <span>{{ item.label }}</span>
      </button>
    </nav>
  </aside>
</template>

<style scoped>
.aw-sidebar {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  gap: 10px;
  padding: 12px;
  overflow-y: auto;
  border: 1px solid var(--aw-border-subtle, var(--line));
  border-radius: var(--aw-radius, 12px);
  background: var(--aw-nav, rgba(20, 24, 30, 0.6));
  scrollbar-width: thin;
}
.aw-side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 4px 8px;
  border-bottom: 1px solid var(--aw-border-subtle, var(--line));
  color: var(--aw-muted, var(--txt-3));
  font-size: 11.5px;
  letter-spacing: 0.04em;
}
.aw-side-head em {
  font-style: normal;
  font-variant-numeric: tabular-nums;
}
.aw-side-hint {
  margin: 6px 4px;
  color: var(--aw-muted, var(--txt-3));
  font-size: 12px;
  line-height: 1.6;
}
.aw-agent-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.aw-agent-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-height: 54px;
  padding: 8px 9px;
  border-left: 2px solid transparent;
  border-radius: 8px;
  cursor: pointer;
  transition: background 140ms var(--ease, ease), border-color 140ms var(--ease, ease);
}
.aw-agent-item:hover {
  background: rgba(255, 255, 255, 0.04);
}
.aw-agent-item.is-active {
  border-left-color: var(--aw-primary, #4878d8);
  background: var(--aw-selected, rgba(38, 53, 77, 0.6));
}
.aw-agent-item strong {
  overflow: hidden;
  color: var(--aw-text, var(--txt));
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aw-agent-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.aw-agent-meta em {
  color: var(--aw-muted, var(--txt-3));
  font-style: normal;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.aw-side-nav {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 4px;
  padding-top: 10px;
  border-top: 1px solid var(--aw-border-subtle, var(--line));
}
.aw-nav-item {
  display: flex;
  align-items: center;
  gap: 9px;
  min-height: 38px;
  padding: 0 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--aw-muted, var(--txt-2));
  font: 13px var(--font-ui);
  text-align: left;
  cursor: pointer;
  transition: background 140ms var(--ease, ease), color 140ms var(--ease, ease);
}
.aw-nav-item svg {
  width: 16px;
  height: 16px;
  flex: none;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.aw-nav-item:hover {
  background: rgba(255, 255, 255, 0.04);
  color: var(--aw-text, var(--txt));
}
.aw-nav-item.is-active {
  background: var(--aw-selected, rgba(38, 53, 77, 0.6));
  color: var(--aw-text, var(--txt));
}
.aw-nav-item.is-active svg {
  color: var(--aw-primary, #4878d8);
}
</style>

