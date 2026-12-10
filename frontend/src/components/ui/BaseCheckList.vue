<script setup lang="ts">
/* BaseCheckList：配置页通用复选列表（知识库 / 对象等），支持本地搜索与禁用项。
 * 只负责“选哪些”，不关心远端分页；选项由调用方按需拉取。 */
import { computed, ref } from 'vue'

export interface CheckOption {
  id: number
  label: string
  hint?: string
  disabled?: boolean
}

const props = withDefaults(
  defineProps<{
    modelValue: number[]
    options: CheckOption[]
    searchable?: boolean
    loading?: boolean
    emptyText?: string
    searchPlaceholder?: string
  }>(),
  {
    searchable: true,
    loading: false,
    emptyText: '暂无可选项',
    searchPlaceholder: '搜索名称或编号',
  },
)

const emit = defineEmits<{ 'update:modelValue': [value: number[]] }>()
const keyword = ref('')

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return props.options
  return props.options.filter((o) =>
    `${o.label} ${o.hint ?? ''}`.toLowerCase().includes(kw),
  )
})

function isOn(id: number): boolean {
  return props.modelValue.includes(id)
}

function toggle(id: number): void {
  const next = isOn(id)
    ? props.modelValue.filter((x) => x !== id)
    : [...props.modelValue, id]
  emit('update:modelValue', next)
}
</script>

<template>
  <div class="check-list">
    <input
      v-if="searchable"
      v-model="keyword"
      class="check-search"
      type="search"
      :placeholder="searchPlaceholder"
    />
    <p v-if="loading" class="check-empty">加载中…</p>
    <p v-else-if="!filtered.length" class="check-empty">{{ emptyText }}</p>
    <div v-else class="check-items">
      <label
        v-for="o in filtered"
        :key="o.id"
        class="check-item"
        :class="{ on: isOn(o.id), off: o.disabled }"
      >
        <input
          type="checkbox"
          :checked="isOn(o.id)"
          :disabled="o.disabled"
          @change="toggle(o.id)"
        />
        <span class="check-label">{{ o.label }}</span>
        <span v-if="o.hint" class="check-hint">{{ o.hint }}</span>
      </label>
    </div>
  </div>
</template>

<style scoped>
.check-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.check-search {
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 8px;
  background: var(--panel, #fff);
  color: var(--txt, #111827);
  font-size: 12.5px;
}
.check-items {
  display: grid;
  gap: 6px;
  max-height: 210px;
  overflow: auto;
  padding: 2px;
}
.check-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 8px;
  background: var(--panel, #fff);
  font-size: 12.5px;
  cursor: pointer;
}
.check-item.on {
  border-color: var(--acc, #91a8cc);
  background: var(--acc-12, rgba(145, 168, 204, 0.14));
}
.check-item.on .check-label {
  color: var(--txt, #e9ecf2);
  font-weight: 600;
}
.check-item input[type='checkbox'] {
  width: 14px;
  height: 14px;
  flex: none;
  accent-color: var(--acc, #91a8cc);
}
.check-item.off {
  opacity: 0.55;
  cursor: not-allowed;
}
.check-label {
  color: var(--txt, #111827);
}
.check-hint {
  margin-left: auto;
  color: var(--txt-3, #6b7280);
  font-size: 11.5px;
}
.check-empty {
  margin: 4px 0;
  color: var(--txt-3, #6b7280);
  font-size: 12px;
}
</style>
