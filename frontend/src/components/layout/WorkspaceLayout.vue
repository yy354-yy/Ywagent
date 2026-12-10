<script setup lang="ts">
/* 工作台骨架：左侧资源目录 / 中间工作区 / 右侧工具面板。
 * 只负责栅格与滚动边界，具体内容由页面通过插槽提供。 */
</script>

<template>
  <div class="ws-layout">
    <slot name="sidebar" />
    <div class="ws-main">
      <slot />
    </div>
    <slot name="tool" />
  </div>
</template>
