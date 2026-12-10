<script setup lang="ts">
/* 右侧工具面板：可收起；窄窗口由 workspace.css 自动转为覆盖式抽屉。
 * 只放“辅助当前工作区”的工具（检索测试、筛选、详情），不承载主业务列表。 */
import AppIcon from '@/components/icons/AppIcon.vue'

withDefaults(
  defineProps<{
    title: string
    desc?: string
    closable?: boolean
  }>(),
  { desc: '', closable: true },
)

defineEmits<{ close: [] }>()
</script>

<template>
  <aside class="ws-tool" role="complementary" :aria-label="title">
    <header class="tool-head">
      <div class="lead">
        <div class="tool-title">{{ title }}</div>
        <p v-if="desc" class="tool-desc">{{ desc }}</p>
      </div>
      <button v-if="closable" type="button" class="tool-close" aria-label="收起面板" @click="$emit('close')">
        <AppIcon name="close" :size="14" />
      </button>
    </header>
    <div class="tool-body">
      <slot />
    </div>
    <slot name="foot" />
  </aside>
</template>

<style scoped>
.lead {
  min-width: 0;
}
</style>
