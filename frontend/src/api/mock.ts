/* 设计定稿 §8 真实业务数据 mock：INC-20261130-000143 全量 */
import type {
  CandidateSet,
  Citation,
  FactCard,
  IncidentDetail,
  SseEvent,
  ToolRun,
} from './types'

export const MOCK_RUN_ID = '01JE8Q7XRUN000143ANALYSIS'

export const mockFactCard: FactCard = {
  incident: {
    id: '01ARZ3NDEKTSV4RRFFQ69G5FAV',
    biz_no: 'INC-20261130-000143',
    title: '订单数据库连接压力',
    severity: 'HIGH',
    status: 'RECOVERING · 回落确认中（确认窗剩 2m41s）',
    occurred_at: '2026-11-30T22:00:14+08:00',
    asset: 'order-db-01 · 金仓主库',
  },
  root_cause_status: {
    conclusion: 'SUSPECTED',
    evidence_completeness: 'PARTIAL',
    review_required: true,
  },
  candidates: [
    {
      asset_id: '01ARZ3NDEKTSV4RRFFQ69G5FAW',
      cause_code: 'CONNECTION_PRESSURE',
      supporting: ['E01', 'E02'],
      missing: ['E03'],
    },
  ],
  impact: {
    observed: ['订单服务', '支付服务'],
    potential: ['库存服务'],
    confirmed_no: [],
    unknown: [],
  },
  metrics: [
    {
      metric_code: 'db.connection_usage',
      value: 96.4,
      unit: 'percent',
      at: '2026-11-30T22:00:14+08:00',
    },
  ],
  tickets: [
    { no: 'TCK-20261130-000088', status: 'PROCESSING' },
    { no: 'EMS-77213', status: 'EXTERNAL_OPEN' },
  ],
  meta: {
    rule_version_id: 12,
    graph_build_id: '01ARZ3NDEKTSV4RRFFQ69G5FAX',
    analysis_version: 3,
  },
}

export const mockTools: ToolRun[] = [
  {
    tool_name: 'query_metrics · order-db-01 / connection_usage',
    status: 'OK',
    duration_ms: 1200,
    summary: '峰值 96.4%，阈值 90',
  },
  {
    tool_name: 'match_rule · DB_CONNECTION_PRESSURE v2',
    status: 'OK',
    duration_ms: 800,
    summary: '判定 suspected · analysis_run v3',
  },
]

export const mockAiText =
  '初步结论：suspected（疑似）——由规则 DB_CONNECTION_PRESSURE v2 命中[1]。连接使用率在 22:00:14 起越过 90% 阈值并持续 5m42s，随后订单服务与支付服务先后出现超时[2]，时间先后关系与连接压力传导路径一致。目前状态已进入回落确认，等待确认窗结束后可判定恢复。注意：连接池等待时间 pool_wait_time 证据缺失（UNKNOWN），尚不能排除应用侧连接泄漏，建议复核后关闭[1]。'

export const mockCitations: Citation[] = [
  { doc_id: 'DB_CONNECTION_PRESSURE v2 · 判定说明', version: 'v2', section: '第 3 节' },
  { doc_id: '数据库连接压力处置 · 运行手册', version: 'v1.4', page: 12 },
]

export const mockCandidateSet: CandidateSet = {
  candidate_set_id: 'CS-001',
  expires_at: new Date(Date.now() + 5 * 60 * 1000).toISOString(),
  options: [
    {
      index: 1,
      label: '订单数据库连接压力',
      summary: 'INC-20261130-000143 · HIGH · 与当前指标吻合',
    },
    {
      index: 2,
      label: '支付链路超时簇',
      summary: '疑为同一根因的下游表现，建议归并',
    },
  ],
}

/** mock SSE 事件序列：evidence.ready → text.delta 分片 → citations.ready → candidates.ready → run.completed，sequence 递增 */
export function buildMockSseEvents(): SseEvent[] {
  const events: SseEvent[] = []
  let seq = 1
  const push = (event: SseEvent['event'], data: Record<string, unknown>) => {
    events.push({ id: seq++, event, data, runId: MOCK_RUN_ID })
  }

  push('run.started', { capability: 'rca', release_version: 'analysis_run v3' })
  push('node.started', { node_id: 'tool_plan_exec', status: 'RUNNING' })
  push('tool.completed', {
    tool_name: mockTools[0].tool_name,
    status: 'OK',
    duration_ms: mockTools[0].duration_ms,
    summary: mockTools[0].summary,
  })
  push('tool.completed', {
    tool_name: mockTools[1].tool_name,
    status: 'OK',
    duration_ms: mockTools[1].duration_ms,
    summary: mockTools[1].summary,
  })
  push('node.completed', { node_id: 'tool_plan_exec', duration_ms: 2100, status: 'OK' })
  push('evidence.ready', { fact_card: mockFactCard })

  // text.delta 分片（按句切，模拟流式）
  const chunks = mockAiText.match(/[^。]+。?/g) ?? [mockAiText]
  for (const c of chunks) push('text.delta', { text: c })

  push('citations.ready', { citations: mockCitations })
  push('candidates.ready', {
    candidate_set_id: mockCandidateSet.candidate_set_id,
    expires_at: new Date(Date.now() + 161_000).toISOString(),
    options: mockCandidateSet.options,
  })
  push('run.completed', {
    final_message_id: '01JE8Q7XMSG000143FINAL',
    usage: { estimated: true },
    explanation: { mode: 'llm', violation_recorded: false },
  })
  return events
}

/* ---------- 详情页静态数据 ---------- */
export const mockIncidentDetail: IncidentDetail = {
  id: 'INC-20261130-000143',
  title: '订单数据库连接压力',
  severity: 'HIGH',
  status: 'RECOVERING · 回落确认中',
  statusRemain: '2m41s',
  impact: '订单服务、支付服务（已观测）；库存服务（潜在）',
  asset: 'order-db-01 · 金仓主库',
  triggeredAt: '2026-11-30 22:00:14',
  timeline: [
    {
      time: '22:00:14',
      text: '触发告警：connection_usage 越限',
      sub: '峰值 96.4%，阈值 90，持续 5m42s · 数据覆盖率 0.94',
      state: 'warn',
    },
    { time: '22:01:02', text: '订单服务超时上升', sub: '归并至本事件 · 下游观测', state: 'normal' },
    { time: '22:02:47', text: '支付服务超时上升', sub: '归并至本事件 · 下游观测', state: 'normal' },
    {
      time: '22:03:10',
      text: '命中规则 DB_CONNECTION_PRESSURE v2',
      sub: '判定 suspected · analysis_run v3',
      state: 'normal',
    },
    { time: '22:03:12', text: '自动建单', sub: 'TCK-20261130-000088', state: 'normal' },
    {
      time: '22:07:03',
      text: '指标回落 · 恢复确认中',
      sub: '确认计时 2m41s · 期间保持 RECOVERING',
      state: 'run',
    },
  ],
  rca: {
    conclusion:
      '数据库连接使用率越限并持续，压力沿依赖传导导致订单、支付链路超时；判定为 suspected，待确认窗结束且无复发即可确认恢复。',
    verdict: 'suspected · 数据库连接压力传导至订单与支付链路',
    evidenceLevel: 'medium · 待 pool_wait_time 补采后复判',
    items: [
      { state: 'SUPPORT', name: 'connection_usage 峰值 96.4%（阈值 90）', meta: '覆盖 0.94' },
      { state: 'SUPPORT', name: '超阈持续 5m42s，时序与告警吻合', meta: 'v2' },
      { state: 'MISSING', name: 'pool_wait_time（连接池等待时间）', meta: 'UNKNOWN' },
    ],
    rule: 'DB_CONNECTION_PRESSURE v2',
    analysisRun: 'analysis_run v3',
  },
  tickets: [
    {
      type: '主单',
      no: 'TCK-20261130-000088',
      system: '内部工单',
      status: { text: '处理中', tone: 'warn' },
      reconcile: { text: '—', tone: 'na' },
      note: '22:03:12 自动创建，关联本事件',
    },
    {
      type: '外部单',
      no: 'EMS-77213',
      system: 'EMS 外部系统',
      status: { text: 'EXTERNAL_OPEN', tone: 'ok' },
      reconcile: { text: '已对账', tone: 'ok' },
      note: '由主单外发，状态已回读对账一致',
    },
    {
      type: '追加记录',
      no: 'APPEND:analysis_v3',
      system: '内部工单',
      status: { text: '追加 ×1', tone: 'na' },
      reconcile: { text: '—', tone: 'na' },
      note: '追加回填 analysis_run v3 结论 suspected 至工单',
    },
  ],
  episodes: [
    {
      episodeNo: 'EP-1',
      start: '2026-11-30 22:00:14',
      end: '—',
      duration: '进行中',
      state: { text: 'RECOVERING', tone: 'warn' },
      note: '首次发作 · connection_usage 越限触发',
    },
  ],
  topology: {
    nodes: [
      { id: 'db', name: 'order-db-01', sub: '金仓主库 · ROOT', tone: 'sev', x: 20, y: 70 },
      { id: 'order', name: '订单服务', sub: '超时 · 已观测', tone: 'sev', x: 250, y: 16 },
      { id: 'pay', name: '支付服务', sub: '超时 · 已观测', tone: 'sev', x: 250, y: 120 },
      { id: 'stock', name: '库存服务', sub: '潜在影响', tone: 'na', x: 470, y: 68 },
    ],
    edges: [
      { from: 'db', to: 'order', hot: true },
      { from: 'db', to: 'pay', hot: true },
      { from: 'order', to: 'stock', hot: false },
      { from: 'pay', to: 'stock', hot: false },
    ],
  },
  reviewNote:
    '本事件由规则 DB_CONNECTION_PRESSURE v2 自动判定，分析引擎 analysis_run v3，结论级别 suspected。因证据 pool_wait_time 缺失（UNKNOWN），不能排除应用侧连接泄漏，请在确认恢复前完成人工复核；确认窗剩余 2m41s，超时未复核将按默认策略保留 RECOVERING 状态并提醒值班工程师。',
  auditNote: '全部时间线与工单动作均已记录操作人与时间戳，对账以外部系统回执为准。',
}

/* ============================================================
 * M1-FE 列表 / 工单 / 任务 / 详情 DTO mock（形状对齐真实契约 camelCase）
 * ============================================================ */
import type {
  IncidentListItem,
  IncidentRecordDto,
  JobDto,
  PageResult,
  TicketDto,
} from './types'

export const mockIncidentList: PageResult<IncidentListItem> = {
  items: [
    { id: '01ARZ3NDEKTSV4RRFFQ69G5FAV', bizNo: 'INC-20261130-000143', title: '订单数据库连接压力', severity: 'HIGH', status: 'RECOVERING', business: '交易域', asset: 'order-db-01', occurredAt: '2026-11-30 22:00:14' },
    { id: '01ARZ3NDEKTSV4RRFFQ69G5FB0', bizNo: 'INC-20261130-000140', title: '支付网关超时簇', severity: 'MEDIUM', status: 'CONFIRMED_RECOVERY', business: '交易域', asset: 'pay-gw-02', occurredAt: '2026-11-30 20:41:02' },
    { id: '01ARZ3NDEKTSV4RRFFQ69G5FB1', bizNo: 'INC-20261130-000138', title: '库存服务慢查询', severity: 'MEDIUM', status: 'PROCESSING', business: '库存域', asset: 'stock-svc-01', occurredAt: '2026-11-30 18:22:51' },
    { id: '01ARZ3NDEKTSV4RRFFQ69G5FB2', bizNo: 'INC-20261130-000131', title: '采集探针心跳缺失', severity: 'LOW', status: 'AUTO_CLOSED', business: '平台域', asset: 'probe-07', occurredAt: '2026-11-30 14:05:37' },
    { id: '01ARZ3NDEKTSV4RRFFQ69G5FB3', bizNo: 'INC-20261129-000127', title: 'Redis 主从切换抖动', severity: 'LOW', status: 'CLOSED', business: '平台域', asset: 'redis-01', occurredAt: '2026-11-29 23:12:08' },
    { id: '01ARZ3NDEKTSV4RRFFQ69G5FB4', bizNo: 'INC-20261129-000119', title: '网关证书即将过期', severity: 'MEDIUM', status: 'PROCESSING', business: '平台域', asset: 'gw-cert', occurredAt: '2026-11-29 16:44:20' },
  ],
  total: 6,
  page: 1,
  pageSize: 20,
}

/** 详情 DTO mock：与 mockIncidentDetail 同源，另含 expectedRevision / episodes / reviews */
export const mockIncidentRecord: IncidentRecordDto = {
  id: '01ARZ3NDEKTSV4RRFFQ69G5FAV',
  bizNo: 'INC-20261130-000143',
  title: '订单数据库连接压力',
  severity: 'HIGH',
  status: 'RECOVERING',
  statusRemain: '2m41s',
  business: '交易域',
  asset: 'order-db-01 · 金仓主库',
  impact: '订单服务、支付服务（已观测）；库存服务（潜在）',
  occurredAt: '2026-11-30 22:00:14',
  expectedRevision: 7,
  episodes: [
    { episodeNo: 'EP-1', startedAt: '2026-11-30 22:00:14', endedAt: null, status: 'RECOVERING', note: '首次发作 · connection_usage 越限触发' },
  ],
  reviews: [
    {
      id: 'REV-000012',
      reviewer: '演示值班工程师',
      actualRootCause: '数据库连接压力传导',
      basis: 'connection_usage 峰值 96.4%，超阈 5m42s，与下游超时时序吻合',
      disposalResult: '扩容连接池，观察中',
      createdAt: '2026-11-30 22:10:00',
    },
  ],
}

export const mockTickets: PageResult<TicketDto> = {
  items: [
    { workOrderId: 88, publicId: 'TCK-20261130-000088', bizNo: 'WO-000088', incidentId: 143, ticketTargetId: 1, targetCode: 'builtin', channel: 'BUILTIN', purpose: 'CREATE', status: 'PROCESSING', severity: 'HIGH', title: '订单库连接数打满，需扩容', revision: 3, createdAt: '2026-11-30 22:03:12' },
    { workOrderId: 89, publicId: 'EMS-77213', bizNo: 'WO-000089', incidentId: 143, ticketTargetId: 2, targetCode: 'ems-prod', channel: 'HTTP', purpose: 'CREATE', status: 'RESOLVED', severity: 'MEDIUM', title: '外部 EMS 通道已开通', revision: 2, createdAt: '2026-11-30 22:05:40', externalNo: 'EMS-77213', externalStatus: 'open' },
    { workOrderId: 90, publicId: 'TCK-20261130-000090', bizNo: 'WO-000090', incidentId: 140, ticketTargetId: 1, targetCode: 'builtin', channel: 'BUILTIN', purpose: 'CREATE', status: 'CLOSED', severity: 'LOW', title: '磁盘水位已回落，关闭工单', revision: 5, createdAt: '2026-11-30 21:20:11', closedAt: '2026-11-30 22:10:00' },
    { workOrderId: 91, publicId: 'ITSM-33017', bizNo: 'WO-000091', incidentId: 138, ticketTargetId: 3, targetCode: 'itsm', channel: 'HTTP', purpose: 'CREATE', status: 'CANCELED', severity: 'MEDIUM', title: '重复发起，已取消', revision: 2, createdAt: '2026-11-30 19:02:33' },
  ],
  total: 4,
  page: 1,
  pageSize: 20,
}

export const mockJobs: PageResult<JobDto> = {
  items: [
    { jobId: 201, publicId: 'JOB00000000000000000000201', type: 'probe.collect', status: 'RUNNING', queue: 'default', attempts: 1, maxAttempts: 8, startedAt: '2026-11-30 22:00:20', finishedAt: null, createdAt: '2026-11-30 22:00:20', revision: 1 },
    { jobId: 198, publicId: 'JOB00000000000000000000198', type: 'rca.analyze', status: 'SUCCESS', queue: 'default', attempts: 1, maxAttempts: 8, startedAt: '2026-11-30 22:03:05', finishedAt: '2026-11-30 22:03:10', createdAt: '2026-11-30 22:03:05', revision: 2 },
    { jobId: 195, publicId: 'JOB00000000000000000000195', type: 'ticket.dispatch', status: 'FAILED', queue: 'egress', attempts: 3, maxAttempts: 8, errorSummary: '外部系统超时：ITSM 无响应', startedAt: '2026-11-30 22:03:12', finishedAt: '2026-11-30 22:03:40', createdAt: '2026-11-30 22:03:12', revision: 2 },
  ],
  total: 3,
  page: 1,
  pageSize: 20,
}
