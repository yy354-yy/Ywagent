<script setup lang="ts">
/* 事件中心：告警归并后的真实事件列表 + 状态/业务筛选 + 分页 */
import { onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import { INCIDENT_STATUS_LABELS, SEVERITY_LABELS, labelOf } from '@/utils/labels'
import type { IncidentListItem, IncidentSeverity } from '@/api/types'
import { useIncidentStore } from '@/stores/incident'

const router = useRouter()
const incident = useIncidentStore()

const page = ref(1)
const pageSize = 20
const statusFilter = ref('')
const businessFilter = ref('')

const STATUS_OPTIONS = [
  { value: '', label: '全部' },
  { value: 'PROCESSING', label: '处理中' },
  { value: 'RECOVERING', label: '回落确认中' },
  { value: 'CONFIRMED_RECOVERY', label: '已确认恢复' },
  { value: 'AUTO_CLOSED', label: '自动关闭' },
  { value: 'CLOSED', label: '已关闭' },
]
const BUSINESS_OPTIONS = [
  { value: '', label: '全部业务' },
  { value: '交易域', label: '交易域' },
  { value: '库存域', label: '库存域' },
  { value: '平台域', label: '平台域' },
]

function severityTone(s: IncidentSeverity): 'critical' | 'warning' | 'ok' | 'neutral' {
  if (s === 'CRITICAL' || s === 'HIGH') return 'critical'
  if (s === 'MEDIUM') return 'warning'
  return 'neutral'
}
function statusTone(s: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (['CLOSED', 'AUTO_CLOSED', 'CONFIRMED_RECOVERY'].includes(s)) return 'ok'
  if (['RECOVERING', 'PROCESSING'].includes(s)) return 'warning'
  return 'neutral'
}

function load(): void {
  void incident.loadList({
    status: statusFilter.value || undefined,
    business: businessFilter.value || undefined,
    page: page.value,
    pageSize,
  })
}

onMounted(load)
watch([statusFilter, businessFilter], () => {
  page.value = 1
  load()
})

const columns: TableColumn[] = [
  { key: 'bizNo', title: '事件编号', width: '196px', mono: true },
  { key: 'title', title: '标题' },
  { key: 'severity', title: '严重度', width: '104px' },
  { key: 'status', title: '状态', width: '138px' },
  { key: 'business', title: '业务', width: '96px' },
  { key: 'asset', title: '资产', width: '150px', mono: true },
  { key: 'occurredAt', title: '触发时间', width: '160px', mono: true },
]

function openDetail(row: unknown): void {
  const it = row as IncidentListItem
  void router.push(`/incidents/${it.bizNo}`)
}
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="事件中心"
    desc="告警按资产与时间窗归并后的事件时间线；点击行进入根因分析、证据清单与关联工单。"
    :total="incident.list?.total ?? 0"
    :page-size="pageSize"
    :loading="incident.loading"
    @update:page="load"
  >
    <template #actions>
      <button class="ghost-action" type="button" :disabled="incident.loading" @click="load">
        <AppIcon name="refresh" :size="13" />刷新
      </button>
    </template>

    <template #filters>
      <div class="seg" role="tablist" aria-label="状态筛选">
        <button
          v-for="o in STATUS_OPTIONS"
          :key="o.value"
          type="button"
          role="tab"
          class="seg-btn"
          :class="{ on: statusFilter === o.value }"
          :aria-selected="statusFilter === o.value"
          @click="statusFilter = o.value"
        >
          {{ o.label }}
        </button>
      </div>
      <span class="filter-sep" />
      <select v-model="businessFilter" class="filter-select" aria-label="业务筛选">
        <option v-for="o in BUSINESS_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
      </select>
    </template>

    <ErrorState v-if="incident.error" :text="incident.error" @retry="load" />
    <BaseTable
      v-else
      :columns="columns"
      :rows="incident.list?.items ?? []"
      row-key="id"
      :loading="incident.loading"
      class="clickable"
      @row-click="openDetail"
    >
      <template #cell-bizNo="{ value }">
        <span class="biz-no">{{ value }}</span>
      </template>
      <template #cell-title="{ value }">
        <span class="row-title">{{ value }}</span>
      </template>
      <template #cell-severity="{ row }">
        <StatusTag :tone="severityTone((row as IncidentListItem).severity)" :text="labelOf(SEVERITY_LABELS, (row as IncidentListItem).severity)" />
      </template>
      <template #cell-status="{ row }">
        <StatusTag :tone="statusTone((row as IncidentListItem).status)" :text="labelOf(INCIDENT_STATUS_LABELS, (row as IncidentListItem).status)" />
      </template>
      <template #cell-asset="{ value }">
        <span class="mono dim">{{ value || '—' }}</span>
      </template>
      <template #cell-occurredAt="{ value }">
        <span class="mono dim">{{ value || '—' }}</span>
      </template>
      <template #empty>
        <EmptyState text="无匹配事件" hint="调整状态或业务筛选后重试" />
      </template>
    </BaseTable>
  </ListPageTemplate>
</template>

<style scoped>
.ghost-action {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 11px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11.5px;
}
.ghost-action:hover:not(:disabled) {
  border-color: var(--line-strong);
  background: rgba(255, 255, 255, 0.06);
  color: var(--txt);
}
.ghost-action:disabled {
  opacity: 0.5;
}
.seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 10px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(0, 0, 0, 0.22);
}
.seg-btn {
  height: 26px;
  padding: 0 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--txt-3);
  font-size: 11px;
  white-space: nowrap;
}
.seg-btn:hover {
  color: var(--txt-2);
}
.seg-btn.on {
  color: var(--txt);
  background: linear-gradient(150deg, rgba(255, 255, 255, 0.13), rgba(255, 255, 255, 0.045));
  box-shadow: var(--edge-strong), 0 2px 6px rgba(0, 0, 0, 0.25);
}
.filter-sep {
  width: 1px;
  height: 18px;
  background: var(--line);
  margin: 0 2px;
}
.filter-select {
  height: 30px;
  padding: 0 10px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  color: var(--txt);
  font-size: 11.5px;
  cursor: pointer;
}
.filter-select:hover {
  border-color: var(--line-strong);
}
.biz-no {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--txt-2);
}
.row-title {
  font-weight: 550;
  color: var(--txt);
}
.dim {
  color: var(--txt-3);
}
.clickable :deep(tbody tr) {
  cursor: pointer;
}
@media (max-width: 1100px) {
  .seg {
    flex-wrap: wrap;
  }
}
</style>
