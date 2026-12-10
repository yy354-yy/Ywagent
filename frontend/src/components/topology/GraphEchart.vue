<template>
  <div ref="el" class="graph-echart" :style="{ height: `${height}px` }" />
</template>

<script setup lang="ts">
/* 图谱关系 ECharts 渲染（力导向布局；深色主题 token 对齐）。
 * nodes: { id, name, group? }；links: { source, target, label? }。
 * id 用业务键（external_key 或 asset_id 字符串），组件内部不做语义解释。
 */
/* 按需引入（tree-shaking）：只注册本组件用到的能力，避免全量 ECharts（~1MB）打进包里 */
import * as echarts from 'echarts/core'
import { GraphChart } from 'echarts/charts'
import { TooltipComponent, LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsType } from 'echarts/core'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

echarts.use([GraphChart, TooltipComponent, LegendComponent, CanvasRenderer])

const props = withDefaults(defineProps<{
  nodes: Array<{ id: string | number; name: string; group?: string; badge?: string }>
  links: Array<{ source: string | number; target: string | number; label?: string }>
  height?: number
}>(), { height: 420 })

const el = ref<HTMLDivElement | null>(null)
let chart: EChartsType | null = null
let ro: ResizeObserver | null = null

/* 类目配色（对齐 theme.css 语义色） */
const PALETTE = ['#66a3ff', '#4cc38a', '#e2a336', '#f2777a', '#8b93a5', '#b58cff']

function render(): void {
  if (!chart) return
  const groups = [...new Set(props.nodes.map((n) => n.group || '默认'))]
  const categories = groups.map((name, i) => ({
    name,
    itemStyle: { color: PALETTE[i % PALETTE.length] },
  }))
  const groupIndex = new Map(groups.map((g, i) => [g, i]))
  chart.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'item',
      backgroundColor: '#1a2028',
      borderColor: 'rgba(230,235,242,0.15)',
      textStyle: { color: '#edf0f4', fontSize: 12 },
      formatter: (p: { dataType: string; name: string; data: { badge?: string; relLabel?: string } }) => {
        if (p.dataType === 'edge') {
          return `${p.name || ''}<br/>关系：${p.data.relLabel ?? ''}`
        }
        return p.data.badge ? `${p.name}（${p.data.badge}）` : p.name
      },
    },
    legend: [{
      data: categories.map((c) => c.name),
      textStyle: { color: '#a3aab7', fontSize: 11 },
      itemWidth: 10,
      itemHeight: 10,
      top: 4,
    }],
    series: [{
      type: 'graph',
      layout: 'force',
      roam: true,
      draggable: true,
      data: props.nodes.map((n) => ({
        id: String(n.id),
        name: n.name,
        category: groupIndex.get(n.group || '默认') ?? 0,
        symbolSize: 34,
        badge: n.badge,
        label: { show: true, color: '#edf0f4', fontSize: 11 },
      })),
      links: props.links.map((l) => ({
        source: String(l.source),
        target: String(l.target),
        relLabel: l.label ?? '',
        lineStyle: { color: 'rgba(230,235,242,0.25)', width: 1.5, curveness: 0.1 },
        label: {
          show: true,
          formatter: (p: { data: { relLabel?: string } }) => p.data.relLabel || '',
          color: '#7f8998',
          fontSize: 10,
        },
      })),
      categories,
      force: { repulsion: 420, edgeLength: 110, gravity: 0.08 },
      emphasis: {
        focus: 'adjacency',
        lineStyle: { width: 3, color: '#66a3ff' },
      },
    }],
  })
}

onMounted(() => {
  if (!el.value) return
  chart = echarts.init(el.value)
  render()
  ro = new ResizeObserver(() => chart?.resize())
  ro.observe(el.value)
})

watch(() => [props.nodes, props.links], () => render(), { deep: true })

onBeforeUnmount(() => {
  ro?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<style scoped>
.graph-echart {
  width: 100%;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel);
}
</style>
