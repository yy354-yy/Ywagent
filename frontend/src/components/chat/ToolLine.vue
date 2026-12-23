<script setup lang="ts">
import type { ToolRun } from '@/api/types'
defineProps<{ tool: ToolRun }>()
const TOOL_ACTIONS: Record<string, string> = {
  'datasource.list_tables': '查询数据库表结构',
  'datasource.describe_table': '读取表字段定义',
  'datasource.query': '执行只读数据查询',
  'datasource.preview': '预览数据源样例',
  'knowledge.search': '检索知识库',
  'knowledge.get_chunk': '读取知识片段',
  'knowledge.list_sets': '列出可用知识库',
  'sql.query': '执行只读 SQL',
  'incidents.list': '查询事件列表',
  'incidents.get': '读取事件详情',
  'metrics.query': '查询运行指标',
  'graph.query': '查询图谱关系',
  'graph.neighbors': '查询关联节点',
}


const status: Record<string,string> = { OK:'成功', SUCCESS:'成功', SUCCEEDED:'成功', FAILED:'失败', TIMEOUT:'超时', DENIED:'无权限', CANCELED:'已停止', DEGRADED:'已降级', SKIPPED:'已跳过' }
</script>
<template>
  <div class="action">
    <span>{{ TOOL_ACTIONS[tool.tool_name] ?? '工具调用' }}</span>
    <span>{{ status[tool.status.toUpperCase()] ?? '状态未知' }}</span>
    <time v-if="Number.isFinite(tool.duration_ms) && tool.duration_ms >= 0">{{ tool.duration_ms }} ms</time>
  </div>
</template>
<style scoped>
.action{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:4px 0;font-size:13px;color:var(--text-secondary)}
time{margin-left:auto;font-size:12px;font-variant-numeric:tabular-nums}
</style>
