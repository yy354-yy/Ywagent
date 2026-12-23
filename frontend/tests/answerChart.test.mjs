import test from 'node:test'
import assert from 'node:assert/strict'
import {chartBlocks, chartData, validDiagram} from '../src/components/chat/chartData.ts'

test('mixed Markdown preserves adjacent code, delays charts until completion',()=>{
  const src = '摘要\n```js\nfoo()\n```\n```echarts\n{"xAxis":{"data":["周一","周二"]},"series":[{"type":"line","data":[2,4]}]}\n```\n结论 [1]'
  assert.equal(chartBlocks(src,true)[0].raw,src)
  const parts=chartBlocks(src,false)
  assert.equal(parts.length,3);assert.match(parts[0].raw,/foo/);assert.match(parts[2].raw,/结论/)
  assert.deepEqual(parts[1].data.labels,['周一','周二']);assert.equal(parts[1].data.series[0].type,'line')
  assert.equal(chartBlocks('```chart\n{}',false)[0].language,'markdown')
})
test('plain JSON and chart wrappers; no custom callbacks, links or images forwarded',()=>{
  const option={title:{text:'负载',link:'https://example.org'},series:[{type:'bar',data:[1,2],symbol:'image://example'}],tooltip:{formatter:'unsafe'},graphic:[{type:'image'}]}
  for(const obj of [option,{option},{echarts:option},{chart:option}]){
    const data=chartBlocks(JSON.stringify(obj),false)[0].data
    assert.equal(data.title,'负载');assert.doesNotMatch(JSON.stringify(data),/https:|image:|unsafe|graphic/)
  }
  assert.equal(chartBlocks('```echarts\n{formatter:()=>1}\n```',false)[0].invalid,true)
  assert.equal(chartBlocks('```json\n{"user":"a"}\n```',false)[0].language,'markdown')
  assert.throws(()=>chartData({type:'custom',data:[1,2]}));assert.throws(()=>chartData({type:'line',data:Array(3000).fill(0)}))
})
test('Chart.js datasets, object rows, donut, scatter and table percentages',()=>{
  assert.deepEqual(chartData({type:'pie',data:{labels:['a','b'],datasets:[{data:[1,2]}]}}).series[0].data,[{name:'a',value:1},{name:'b',value:2}])
  assert.equal(chartData({type:'donut',data:[{name:'A',value:4}]}).series[0].donut,true)
  assert.equal(chartData([{month:'jan',cpu:3,ram:5}]).series.length,2)
  assert.deepEqual(chartData({type:'scatter',data:[[1,2],[3,4]]}).series[0].data,[[1,2],[3,4]])
  const table='|时间|使用率|\n|---|---|\n|上午|12%|\n|下午|20%|'
  assert.deepEqual(chartBlocks(table,false)[0].data.series[0].data,[12,20]);assert.equal(chartBlocks(table.replace('12%','待核实'),false)[0].language,'markdown')
})
test('mermaid diagram allowlist rejects navigation, markup, directives and script',()=>{
  for(const v of ['flowchart TD\nA[入口] --> B[结束]','sequenceDiagram\nA->>B: 检查','pie\n "A":2'])assert.equal(validDiagram(v),true)
  for(const v of ['click A "https://invalid"','%%{init: {}}%%','<script>','style A color:red','url(test)','javascript:alert(1)','<img src=x>','@import x'])assert.equal(validDiagram('graph LR\nA-->B\n'+v),false)
})
