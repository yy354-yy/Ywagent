<script setup lang="ts">
/* 数据源管理统一页签（M4-56）
 * 三个页签共用「数据源管理」菜单：数据库连接 / 上游接口 / 图数据库。
 * 各页只负责自己的能力，页签只做导航，不改变现有路由。 */
defineProps<{ active: 'db' | 'ingest' | 'graph' }>()
</script>

<template>
  <nav class="ds-tabs" aria-label="数据源管理页签">
    <RouterLink to="/datasources" class="ds-tab" :class="{ on: active === 'db' }">
      数据库连接
      <em>平台主动连库取数</em>
    </RouterLink>
    <RouterLink to="/datasources/ingest" class="ds-tab" :class="{ on: active === 'ingest' }">
      上游接口
      <em>外部推送告警/数据</em>
    </RouterLink>
    <RouterLink to="/graph-config" class="ds-tab" :class="{ on: active === 'graph' }">
      图数据库
      <em>Neo4j 连接与默认库</em>
    </RouterLink>
  </nav>
</template>

<style scoped>
.ds-tabs {
  display: flex;
  gap: 4px;
  margin-bottom: 14px;
  border-bottom: 1px solid var(--line);
}
.ds-tab {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 14px 9px;
  color: var(--txt-2);
  text-decoration: none;
  font-size: 13px;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
  transition: color 0.15s ease, border-color 0.15s ease;
}
.ds-tab em {
  font-style: normal;
  font-size: 11px;
  color: var(--txt-3);
}
.ds-tab:hover {
  color: var(--txt);
}
.ds-tab.on {
  color: var(--txt);
  border-bottom-color: var(--acc, #91a8cc);
}
.ds-tab.on em {
  color: var(--txt-2);
}
</style>
