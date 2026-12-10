<script setup lang="ts">
/* 对话策略分组卡片：字段目录来自后端 schema，按 group 分组渲染。
 * 宽屏 2×2 网格，中栏不足 720px 时自然单列；值通过 v-model 回写页面草稿。 */
import { computed } from 'vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import type {
  ConversationPolicyFieldDto,
  ConversationPolicySchemaDto,
} from '@/api/types'

const props = defineProps<{
  schema: ConversationPolicySchemaDto | null
  loading?: boolean
}>()

const model = defineModel<Record<string, boolean | number>>({ required: true })

const groups = computed(() => {
  const map = new Map<string, ConversationPolicyFieldDto[]>()
  for (const field of props.schema?.fields ?? []) {
    const list = map.get(field.group) ?? []
    list.push(field)
    map.set(field.group, list)
  }
  return [...map.entries()].map(([name, fields]) => ({ name, fields }))
})

function boolValue(key: string): boolean {
  return Boolean(model.value[key])
}

function intValue(key: string): number {
  const value = Number(model.value[key])
  return Number.isFinite(value) ? value : 0
}

function setBool(key: string, value: boolean): void {
  model.value[key] = value
}

function setInt(key: string, event: Event): void {
  const raw = (event.target as HTMLInputElement).value
  model.value[key] = raw === '' ? 0 : Number(raw)
}
</script>

<template>
  <section class="aw-panel policy-panel">
    <header class="panel-head">
      <div>
        <h3>对话策略</h3>
        <p>保存的是草稿；发布后才会进入线上活动快照。</p>
      </div>
    </header>

    <p v-if="loading" class="panel-hint">策略字段加载中…</p>
    <p v-else-if="!schema" class="panel-hint">
      策略字段目录不可用，当前只保留已有取值；可稍后重试。
    </p>

    <div v-if="groups.length" class="policy-grid">
      <fieldset v-for="group in groups" :key="group.name" class="policy-group">
        <legend>{{ group.name }}</legend>
        <div
          v-for="field in group.fields"
          :key="field.key"
          class="policy-field"
        >
          <div class="policy-label">
            <span>{{ field.label }}</span>
            <small>{{ field.description }}</small>
            <em v-if="field.enforced === false">到期清理由后台执行</em>
          </div>
          <div class="policy-control">
            <BaseSwitch
              v-if="field.type === 'boolean'"
              size="sm"
              :model-value="boolValue(field.key)"
              :label="field.label"
              @change="(value: boolean) => setBool(field.key, value)"
            />
            <input
              v-else
              class="policy-num"
              type="number"
              :value="intValue(field.key)"
              :min="field.min"
              :max="field.max"
              @input="setInt(field.key, $event)"
            />
          </div>
        </div>
      </fieldset>
    </div>
  </section>
</template>

<style scoped>
.aw-panel {
  min-width: 0;
  padding: var(--aw-padding, 20px);
  border: 1px solid var(--aw-border-subtle, var(--line));
  border-radius: var(--aw-radius, 12px);
  background: var(--aw-surface, rgba(24, 30, 40, 0.5));
}
.panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.panel-head h3 {
  margin: 0;
  color: var(--aw-text, var(--txt));
  font-size: 15px;
  font-weight: 640;
  letter-spacing: -0.01em;
}
.panel-head p {
  margin: 4px 0 0;
  color: var(--aw-muted, var(--txt-3));
  font-size: 12px;
  line-height: 1.5;
}
.panel-hint {
  margin: 6px 0 0;
  color: var(--aw-muted, var(--txt-3));
  font-size: 12px;
}
.policy-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}
.policy-group {
  min-width: 0;
  margin: 0;
  padding: 6px 12px 10px;
  border: 1px solid var(--aw-border-subtle, var(--line));
  border-radius: 10px;
}
.policy-group legend {
  padding: 0 4px;
  color: var(--aw-muted, var(--txt-3));
  font-size: 11px;
  letter-spacing: 0.04em;
}
.policy-field {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
  padding: 8px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.045);
}
.policy-field:first-of-type {
  border-top: 0;
}
.policy-label {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  color: var(--aw-text, var(--txt));
  font-size: 13px;
  line-height: 1.4;
}
.policy-label small {
  color: var(--aw-muted, var(--txt-3));
  font-size: 11.5px;
  line-height: 1.55;
}
.policy-label em {
  color: var(--aw-warning, #e3bd78);
  font-style: normal;
  font-size: 11px;
}
.policy-control {
  display: flex;
  align-items: center;
  flex: none;
  min-height: 24px;
}
.policy-num {
  width: 112px;
  height: var(--aw-control-height, 38px);
  padding: 0 9px;
  border: 1px solid var(--aw-border, var(--line));
  border-radius: var(--aw-control-radius, 7px);
  background: var(--aw-input, rgba(0, 0, 0, 0.24));
  color: var(--aw-text, var(--txt));
  font: 13px var(--font-mono);
  font-variant-numeric: tabular-nums;
}
@container (min-width: 720px) {
  .policy-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 559px) {
  .policy-field {
    flex-wrap: wrap;
  }
}
</style>
