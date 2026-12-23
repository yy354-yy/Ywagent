<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChartColumn, CodeXml, Download } from 'lucide-vue-next'
import type { ChartBlock } from './chartData'
const props = defineProps<{ block: ChartBlock }>()
const host = ref<HTMLDivElement>()
const mode = ref<'chart'|'code'|'table'>(props.block.table?'table':props.block.invalid?'code':'chart')
const error = ref(!!props.block.invalid)
const loaded = ref(false)
const busy = computed(()=>mode.value==='chart' && !loaded.value && !error.value)
let chart: ReturnType<typeof import('./chartRenderer').draw> | undefined
let image: HTMLImageElement | undefined
let controller: AbortController | undefined
let observer: ResizeObserver | undefined
let intersection: IntersectionObserver | undefined
let visible = false
async function render() {
  const el = host.value
  if (!el || loaded.value || controller || !visible || mode.value!=='chart' || !el.clientWidth) return
  const task = controller = new AbortController()
  try {
    if (props.block.data) {
      const {draw} = await import('./chartRenderer')
      if (task.signal.aborted) return
      chart = draw(el,props.block.data)
    } else if (props.block.mermaid) {
      const {diagram} = await import('./safeDiagram')
      if (task.signal.aborted) return
      const img = await diagram(props.block.raw,task.signal)
      if (task.signal.aborted) return
      image = img
      el.replaceChildren(img)
    } else throw Error()
    loaded.value = true
  } catch {
    if (!task.signal.aborted) {error.value=true;mode.value='code'}
  }
}
function dispose() {
  controller?.abort();controller=undefined;chart?.dispose();chart=undefined;image=undefined
  host.value?.replaceChildren();loaded.value=false
}
watch(()=>props.block.raw,()=>{dispose();error.value=!!props.block.invalid;mode.value=props.block.table?'table':error.value?'code':'chart';void nextTick(render)})
watch(mode,()=>nextTick(render))
onMounted(()=>{
  observer=new ResizeObserver(()=>{if(host.value?.clientWidth){chart?.resize();void render()}})
  observer.observe(host.value!)
  intersection=new IntersectionObserver(entries=>{visible=entries[0].isIntersecting;void render()},{rootMargin:'240px'})
  intersection.observe(host.value!)
})
onBeforeUnmount(()=>{observer?.disconnect();intersection?.disconnect();dispose()})
function download() {
  const link = document.createElement('a')
  if (mode.value==='code') {
    const url=URL.createObjectURL(new Blob([props.block.raw],{type:'text/plain'}))
    link.href=url;link.download='chart.txt';setTimeout(()=>URL.revokeObjectURL(url),1000)
  } else {
    link.download='chart.png'
    if (chart) link.href=chart.png()
    else if (image) {
      const canvas=document.createElement('canvas')
      canvas.width=image.naturalWidth;canvas.height=image.naturalHeight
      const ctx=canvas.getContext('2d')!
      ctx.fillStyle='white';ctx.fillRect(0,0,canvas.width,canvas.height);ctx.drawImage(image,0,0)
      link.href=canvas.toDataURL()
    } else return
  }
  link.click()
}
</script>
<template>
  <section class="answer-chart">
    <header>
      <strong>{{block.data?.title || (block.mermaid?'Mermaid':'数据图表')}}</strong>
      <button v-if="block.table" :aria-pressed="mode==='table'" @click="mode='table'">表格</button>
      <button v-if="!error" :aria-pressed="mode==='chart'" @click="mode='chart'"><ChartColumn :size="14" />图表</button>
      <button :aria-pressed="mode==='code'" @click="mode='code'"><CodeXml :size="14" />源码</button>
      <button v-if="mode!=='table'" :disabled="busy" :title="mode==='chart'?'下载 PNG':'下载源码'" aria-label="下载" @click="download"><Download :size="15" /></button>
    </header>
    <slot v-if="mode==='table'" />
    <div v-show="mode==='chart'" ref="host" class="plot" :class="{diagram:block.mermaid}" role="img" :aria-label="block.data?.title || '图表'" />
    <p v-if="busy" role="status">图表加载中…</p>
    <p v-if="error" role="status">图表格式不支持或无法安全渲染，已保留原文。</p>
    <pre v-if="mode==='code'"><code>{{block.raw}}</code></pre>
  </section>
</template>
<style scoped>
.answer-chart{border:1px solid var(--line);border-radius:12px;overflow:hidden;background:var(--surface);margin:12px 0;min-width:0}
header,button{display:flex;align-items:center;gap:5px}header{padding:7px 10px;background:var(--surface-muted);flex-wrap:wrap}
strong{flex:1;min-width:75px;font-size:13px}button{font-size:12px;background:transparent;border:none;border-radius:6px;color:var(--text-secondary);cursor:pointer;padding:6px}
button:hover,button[aria-pressed=true]{color:var(--brand);background:var(--brand-soft)}button:disabled{opacity:.4;cursor:default}
.plot{height:300px;min-width:0}.diagram{background:white;min-height:100px;height:auto;max-height:560px;overflow:auto;padding:10px}.diagram :deep(img){display:block;margin:auto;width:auto;max-width:100%}
p{font-size:13px;color:var(--text-muted);margin:8px 12px}pre{overflow:auto;max-height:400px;padding:12px;margin:0;font:13px/21px var(--font-mono)}
</style>
