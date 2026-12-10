<script setup lang="ts">
/* 资源目录栏：纵向列表 + 可选搜索；大量目录时独立滚动。
 * 选中项用 2px 细色条 + L3 底色标记，不使用整块发光卡片。 */
withDefaults(
  defineProps<{
    title: string
    desc?: string
    meta?: string
    searchable?: boolean
    search?: string
    searchPlaceholder?: string
  }>(),
  { desc: '', meta: '', searchable: false, search: '', searchPlaceholder: '搜索目录' },
)

const emit = defineEmits<{ 'update:search': [value: string] }>()

function onSearch(event: Event) {
  emit('update:search', (event.target as HTMLInputElement).value)
}
</script>

<template>
  <aside class="ws-side">
    <header class="ws-side-head">
      <div class="lead">
        <div class="ws-side-title">{{ title }}</div>
        <p v-if="desc" class="ws-side-desc">{{ desc }}</p>
      </div>
      <slot name="head-action" />
      <span v-if="meta" class="ws-side-meta">{{ meta }}</span>
    </header>
    <div v-if="searchable" class="ws-side-search">
      <input
        type="search"
        :value="search"
        :placeholder="searchPlaceholder"
        :aria-label="searchPlaceholder"
        @input="onSearch"
      />
    </div>
    <nav class="ws-nav" :aria-label="title">
      <slot />
    </nav>
    <slot name="foot" />
  </aside>
</template>

<style scoped>
.lead {
  min-width: 0;
}
</style>
