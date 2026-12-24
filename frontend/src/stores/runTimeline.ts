import type { RunNode, SseEvent, ToolRun } from '@/api/types'

export interface Stage extends RunNode {
  key?: string
  start: number
  channels: Stage[]
  count?: number
  skipped?: boolean
  tools?: ToolRun[]
  missingStart?: boolean
}
export interface Timeline {
  runId: string
  task: string
  start: number
  end?: number
  duration?: number
  manual?: boolean
  tools?: ToolRun[]
  localStart?: number
  status: 'running' | 'completed' | 'failed' | 'canceled'
  stages: Stage[]
  expanded: boolean
  answered: boolean
}
const tasks: Record<string, string> = {
  DIRECT: '普通问答', GENERATION: '普通问答', QA: '知识问答', RETRIEVAL: '知识检索',
  RCA: '根因分析', PLAN_RCA: '根因分析', PLAN_TOOL: '多步查询', TOOL: '实时查询',
  CONTROLLED: '操作指引', CLARIFY: '问题澄清', IMPACT: '影响分析', LOG: '日志分析', FILE: '文件分析',
}
const labels: Record<string, string> = {
  decision: '理解问题', retrieve: '检索知识', compose: '生成回答', validate: '核验结论',
  factcard: '识别故障', format: '整理结果', plan_execute: '多路取证', tool_query: '查询数据',
  clarify: '澄清问题', controlled: '生成指引', tool_plan_exec: '执行取证计划',
  artifact_generate: '生成文件',
  exact: '精确匹配', keyword: '关键词', vector: '语义', graph: '图谱',
}
export function label(stage: Stage) {
  return stage.skipped ? '跳过知识检索' : labels[stage.node_id] ?? '执行步骤'
}
export function newTimeline(runId: string): Timeline {
  return { runId, start: Date.now(), localStart: Date.now(), status: 'running', task: '', stages: [], expanded: true, answered: false }
}
function finish(stage: Stage, status: string, time: number, duration?: unknown) {
  stage.status = status
  stage.duration_ms = typeof duration === 'number' && duration >= 0 ? duration : stage.missingStart ? undefined : Math.max(0, time - stage.start)
  for (const child of stage.channels) {
    if (child.status === 'RUNNING') finish(child, 'INTERRUPTED', time)
  }
}
export function updateTimeline(run: Timeline, ev: SseEvent) {
  const d = ev.data
  const time = Date.parse(ev.ts ?? String(d.ts ?? '')) || Date.now()
  run.start = Math.min(run.start, time)
  switch (ev.event) {
    case 'run.started':
      if (!run.stages.length) run.start = time
      run.task = tasks[String(d.resolved_capability ?? d.capability).toUpperCase()] ?? ''
      break
    case 'node.started':
    case 'node.completed': {
      if (typeof d.node_id !== 'string' || !d.node_id) return
      const completed = ev.event === 'node.completed'
      const attempt = Number(d.attempt) || (completed ? [...run.stages].reverse().find(
        s => s.node_id === d.node_id && s.status === 'RUNNING')?.attempt : null) || 1
      let stage = run.stages.find(s => s.node_id === d.node_id && s.attempt === attempt)
      if (!stage) {
        stage = { node_id: d.node_id, attempt, status: 'RUNNING', start: time, missingStart: completed, channels: [], skipped: d.skipped === true }
        run.stages.push(stage)
      }
      if (completed) {
        finish(stage, String(d.status ?? 'UNKNOWN'), time, d.duration_ms)
        if (stage.status === 'FAILED') run.expanded = true
      }
      break
    }
    case 'tool.completed': {
      const parents = run.stages.filter(s => d.node_id ? s.node_id === d.node_id : s.status === 'RUNNING')
      const owner = parents.length === 1 ? parents[0] : run
      const tools = owner.tools ??= []
      tools.push({
        tool_name: String(d.tool_name ?? ''), status: String(d.status ?? 'UNKNOWN'),
        duration_ms: typeof d.duration_ms === 'number' ? d.duration_ms : NaN,
        summary: '', // Generic tool output has no public-summary contract.
      })
      break
    }
    case 'retrieval.progress': {
      const parent = [...run.stages].reverse().find(s => s.status === 'RUNNING')
      if (!parent || typeof d.channel_id !== 'string' || typeof d.channel !== 'string') return
      let row = parent.channels.find(s => s.key === d.channel_id)
      if (!row) {
        row = { key: d.channel_id, node_id: d.channel, attempt: 1, status: 'RUNNING', start: time, channels: [], missingStart: d.status !== 'RUNNING' }
        parent.channels.push(row)
      }
      if (d.status !== 'RUNNING') {
        finish(row, String(d.status), time, d.duration_ms)
        if (typeof d.count === 'number' && Number.isSafeInteger(d.count) && d.count >= 0) row.count = d.count
      }
      break
    }
    case 'text.delta':
      if (!run.answered && typeof d.text === 'string' && d.text.length) {
        run.answered = true
        if (!run.manual) run.expanded = false
      }
      break
    case 'run.failed':
    case 'run.interrupted':
    case 'run.completed':
    case 'run.canceled': {
      run.end = time
      if (typeof d.duration_ms === 'number' && d.duration_ms >= 0) run.duration = d.duration_ms
      if (ev.event === 'run.completed' && !run.manual) run.expanded = false
      run.status = ev.event === 'run.completed' ? 'completed' : ev.event === 'run.canceled' ? 'canceled' : 'failed'
      if (run.status === 'failed') run.expanded = true
      for (const stage of run.stages) {
        if (stage.status === 'RUNNING') finish(stage, ev.event === 'run.failed' ? 'FAILED' : 'INTERRUPTED', time)
      }
    }
  }
}
