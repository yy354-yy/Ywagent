<script setup lang="ts">
/* 智能体配置工作台 · 右栏：只读概览（发布状态、修订、关联资源、线上版本）。
 * 不承载可编辑字段，也不重复中栏操作。 */
import StatusTag from '@/components/ui/StatusTag.vue'
import { COMMON_STATUS_LABELS, labelOf } from '@/utils/labels'

const props = defineProps<{
  status: string
  revision: number | null
  knowledgeCount: number
  ruleName: string
  toolName: string
  online: string
  dirty: boolean
}>()

function tone(status: string): 'ok' | 'warning' | 'neutral' | 'critical' {
  if (status === 'PUBLISHED' || status === 'ACTIVE') return 'ok'
  if (status === 'DISABLED' || status === 'SUPERSEDED') return 'neutral'
  if (status === 'DRAFT' || status === 'READY') return 'warning'
  return 'critical'
}
</script>

<template>
  <div class="overview">
    <section class="aw-panel">
      <h3>配置概览</h3>
      <dl class="kv">
        <div>
          <dt>发布状态</dt>
          <dd>
            <StatusTag
              v-if="status"
              :tone="tone(status)"
              :text="labelOf(COMMON_STATUS_LABELS, status)"
            />
            <span v-else>—</span>
          </dd>
        </div>
        <div>
          <dt>当前修订</dt>
          <dd class="num">{{ revision ?? '—' }}</dd>
        </div>
        <div>
          <dt>知识集</dt>
          <dd class="num">{{ knowledgeCount }}</dd>
        </div>
        <div>
          <dt>规则集</dt>
          <dd :title="ruleName">{{ ruleName || '—' }}</dd>
        </div>
        <div>
          <dt>工具集</dt>
          <dd :title="toolName">{{ toolName || '—' }}</dd>
        </div>
      </dl>
    </section>

    <section class="aw-panel">
      <h3>线上版本</h3>
      <p class="online">{{ online }}</p>
      <p v-if="dirty" class="unsaved">存在未保存修改</p>
      <p class="note">保存只写草稿；发布后才会切换线上活动指针。</p>
    </section>
  </div>
</template>

<style scoped>
.overview {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}
.aw-panel {
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--aw-border-subtle, var(--line));
  border-radius: var(--aw-radius, 12px);
  background: var(--aw-surface, rgba(24, 30, 40, 0.5));
}
h3 {
  margin: 0 0 10px;
  color: var(--aw-text, var(--txt));
  font-size: 13px;
  font-weight: 640;
}
.kv {
  display: flex;
  flex-direction: column;
  gap: 0;
  margin: 0;
}
.kv > div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 32px;
  border-top: 1px solid rgba(255, 255, 255, 0.045);
}
.kv > div:first-child {
  border-top: 0;
}
.kv dt {
  color: var(--aw-muted, var(--txt-3));
  font-size: 12px;
}
.kv dd {
  max-width: 62%;
  margin: 0;
  overflow: hidden;
  color: var(--aw-text, var(--txt));
  font-size: 12.5px;
  text-align: right;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.kv dd.num {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}
.online {
  margin: 0;
  color: var(--aw-muted, var(--txt-2));
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.unsaved {
  display: inline-block;
  margin: 10px 0 0;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(227, 189, 120, 0.14);
  color: var(--aw-warning, #e3bd78);
  font-size: 11px;
}
.note {
  margin: 10px 0 0;
  color: var(--aw-muted, var(--txt-3));
  font-size: 11.5px;
  line-height: 1.6;
}
</style>
