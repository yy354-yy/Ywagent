<script setup lang="ts">
/* 列表页模板：统一页头 + 筛选条 + 内容（默认插槽）+ 分页
 * 业务页只需提供 title/desc、筛选插槽与表格；视觉由全局材质统一。 */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    title: string
    desc?: string
    total?: number
    page?: number
    pageSize?: number
    loading?: boolean
    embedded?: boolean
  }>(),
  { desc: '', total: 0, page: 1, pageSize: 20, loading: false, embedded: false },
)

const emit = defineEmits<{ 'update:page': [page: number] }>()

const totalPages = computed(() => Math.max(1, Math.ceil(props.total / props.pageSize)))

function go(p: number): void {
  if (p < 1 || p > totalPages.value || p === props.page) return
  emit('update:page', p)
}
</script>

<template>
  <div class="list-page" :class="embedded ? 'list-page--embedded' : 'page'">
    <header class="page-head list-page__head">
      <div class="list-page__heading">
        <h1 class="page-title">{{ title }}</h1>
        <p v-if="desc" class="page-desc">{{ desc }}</p>
        <slot name="desc" />
      </div>
      <div class="list-page__actions"><slot name="actions" /></div>
    </header>

    <div v-if="$slots.filters" class="list-page__filters">
      <slot name="filters" />
    </div>

    <div class="list-page__body" :class="{ 'is-loading': loading }">
      <slot />
    </div>

    <footer class="list-page__pager">
      <span class="list-page__total">共 {{ total }} 条 · 第 {{ page }}/{{ totalPages }} 页</span>
      <div class="list-page__pager-btns">
        <button class="pager-btn focusable" type="button" :disabled="page <= 1" @click="go(page - 1)">上一页</button>
        <button class="pager-btn focusable" type="button" :disabled="page >= totalPages" @click="go(page + 1)">下一页</button>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.list-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 100%;
}
.list-page--embedded {
  padding: 0;
}
.list-page__head {
  margin-bottom: 2px;
}
.list-page__heading {
  min-width: 0;
}
.list-page__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.list-page__filters {
  display: flex;
  align-items: center;
  gap: 9px;
  flex-wrap: wrap;
  padding: 9px 12px;
  border-radius: 13px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(255, 255, 255, 0.024);
  box-shadow: var(--edge);
}
.list-page__body {
  flex: 1;
  min-width: 0;
  transition: opacity 180ms ease;
}
.list-page__body.is-loading {
  opacity: 0.62;
}
.list-page__pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 2px;
}
.list-page__total {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--txt-3);
}
.list-page__pager-btns {
  display: flex;
  gap: 7px;
}
.pager-btn {
  height: 28px;
  padding: 0 12px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11.5px;
  cursor: pointer;
  transition: background 160ms ease, color 160ms ease, border-color 160ms ease;
}
.pager-btn:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.07);
  border-color: var(--line-strong);
  color: var(--txt);
}
.pager-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
</style>
