<script setup lang="ts">
/* 详情页头部 Hero：标题 + 严重度 + 状态 + 影响 + 操作 */
import AppIcon from '@/components/icons/AppIcon.vue'
import type { IncidentDetail } from '@/api/types'
import { INCIDENT_STATUS_LABELS, SEVERITY_LABELS, labelOf } from '@/utils/labels'

const props = defineProps<{ detail: IncidentDetail }>()
</script>

<template>
  <div class="d-head fade-in">
    <div class="crumb">
      进行中事件<span>/</span><span class="mono">{{ props.detail.id }}</span>
    </div>
    <div class="d-title">
      <h1>{{ props.detail.title }}</h1>
      <span class="pill sev"><span class="dot sev" />{{ labelOf(SEVERITY_LABELS, props.detail.severity) }}</span>
      <div class="d-actions">
        <button class="btn"><AppIcon name="refresh" :size="13" />复核</button>
        <button class="btn"><AppIcon name="chat" :size="13" />转入对话</button>
        <button class="btn pri"><AppIcon name="check" :size="13" />确认恢复</button>
      </div>
    </div>
    <div class="d-meta">
      <span class="it"><b>状态</b><span class="dot warn" />{{ labelOf(INCIDENT_STATUS_LABELS, props.detail.status) }}（确认窗剩 <span class="mono txt-warn">{{ props.detail.statusRemain }}</span>）</span>
      <span class="it"><b>影响范围</b>{{ props.detail.impact }}</span>
      <span class="it"><b>资产</b><span class="mono">{{ props.detail.asset }}</span></span>
      <span class="it"><b>触发</b><span class="mono">{{ props.detail.triggeredAt }}</span></span>
    </div>
  </div>
</template>

<style scoped>
.d-head {
  background: var(--panel);
  border-bottom: 1px solid var(--line);
  padding: 18px 28px;
}
.crumb {
  font-size: 12px;
  color: var(--txt-3);
  margin-bottom: 8px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.crumb .mono {
  color: var(--txt-2);
}
.d-title {
  display: flex;
  align-items: flex-start;
  gap: 14px;
}
h1 {
  font-size: 20px;
  font-weight: 700;
}
.d-actions {
  margin-left: auto;
  display: flex;
  gap: 8px;
}
.d-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 28px;
  margin-top: 10px;
  font-size: 12.5px;
  color: var(--txt-2);
}
.it b {
  font-weight: 400;
  color: var(--txt-3);
  margin-right: 8px;
}
.txt-warn {
  color: var(--warn);
}
</style>
