import * as echarts from 'echarts/core'
import { BarChart, LineChart, PieChart, ScatterChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { ChartData } from './chartData'

echarts.use([BarChart, LineChart, PieChart, ScatterChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])
export function draw(host: HTMLElement, model: ChartData) {
  const chart = echarts.init(host, undefined, { renderer: 'canvas' })
  const pie = model.series[0].type === 'pie'
  const pairs = model.series.some(series=>series.data.some(Array.isArray))
  const category = { type:'category', data:model.labels.length ? model.labels : Array.from({length:Math.max(...model.series.map(s=>s.data.length))},(_,i)=>String(i+1)), axisLabel:{hideOverlap:true,overflow:'truncate',width:90} }
  const value = { type:'value' }
  function paint() {
    const css = getComputedStyle(host)
    const color = css.getPropertyValue('--text-secondary').trim() || '#47566f'
    const line = css.getPropertyValue('--line').trim() || '#dfe6f0'
    const axis = (settings:object,name:string)=>({...settings,name,nameGap:10,axisLabel:{color,hideOverlap:true},splitLine:{lineStyle:{color:line}}})
    chart.setOption({
      animation:false, color:['#3976db','#14a38a','#ec9a37','#9766de','#df607a','#36a8c8'],
      textStyle:{color}, backgroundColor:css.getPropertyValue('--surface').trim() || '#fff',
      tooltip:{renderMode:'richText',trigger:pie || pairs ? 'item':'axis',confine:true},
      legend:{show:pie || model.series.length>1,type:'scroll',bottom:2,textStyle:{color},pageTextStyle:{color}},
      ...(!pie ? {grid:{containLabel:true,left:12,right:Math.max(18,model.x.length*9),bottom:model.series.length>1?40:12,top:32},
        xAxis:axis(model.horizontal || pairs ? value : category,model.x),yAxis:axis(model.horizontal ? category : value,model.y)} : {}),
      series:model.series.map(s=>({type:s.type,name:s.name,data:s.data,stack:s.stack,smooth:s.smooth,
        ...(pie?{radius:s.donut?['31%','54%']:'54%',center:['50%','46%'],label:{color,overflow:'truncate',width:80}}:{})}))
    },true)
  }
  try { paint() } catch (err) { chart.dispose(); throw err }
  const observer = new MutationObserver(paint)
  observer.observe(document.body,{attributes:true,attributeFilter:['class']})
  return { dispose(){observer.disconnect();chart.dispose()}, resize(){chart.resize()}, png(){return chart.getDataURL({type:'png',pixelRatio:2})} }
}
