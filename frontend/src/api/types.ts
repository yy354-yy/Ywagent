import type { ApiError } from './client'
import type { ChatFileItem } from '@/utils/chatFiles'

/** 07-接口契约 §4 SSE 事件全集（前端消费到的子集 + 透传） */
export type SseEventType =
  | 'run.started'
  | 'node.started'
  | 'node.completed'
  | 'retrieval.progress'
  | 'tool.completed'
  | 'evidence.ready'
  | 'candidates.ready'
  | 'text.delta'
  | 'reasoning.delta'
  | 'reasoning.done'
  | 'citations.ready'
  | 'file.created'
  | 'file.updated'
  | 'file.ready'
  | 'file.failed'
  | 'files.ready'
  | 'run.completed'
  | 'run.failed'
  | 'run.canceled'
  | 'run.interrupted'
  | 'heartbeat'

export interface SseEvent {
  id: number // = sequence
  event: SseEventType
  data: Record<string, unknown>
  runId: string
  ts?: string
}

export interface FactCard {
  incident: {
    id: string
    status: string
    occurred_at: string
    biz_no: string
    title?: string
    severity?: string
    asset?: string
  }
  root_cause_status: {
    // 07-接口契约 §3：后端诊断 DTO 字段（conclusion=CONFIRMED/SUSPECTED/INSUFFICIENT/
    // MANUAL_REQUIRED/NORMAL；evidence_completeness=COMPLETE/PARTIAL/UNKNOWN）
    conclusion: string | null
    evidence_completeness: string | null
    review_required: boolean
  }
  candidates: Array<{
    asset_id: string
    cause_code: string
    supporting: string[]
    missing: string[]
  }>
  impact: {
    observed: string[]
    potential: string[]
    confirmed_no: string[]
    unknown: string[]
  }
  metrics: Array<{ metric_code: string; value: number; unit: string; at: string }>
  /** M4-55：工单下线，事实卡改为规则动作执行记录 */
  intents?: Array<{
    type: string
    rule_code?: string | null
    status?: string | null
    reason?: string | null
  }>
  meta: {
    analysis_version: number | null
    rule_version_id?: number | null
    job_id?: number | null
    graph_build_id?: string | null
  }
}

export interface Citation {
  doc_id: string
  doc_name?: string
  /** 文档版本号（展示为 v1、v2），不是段号 */
  version: string
  /** 命中段序号（引用定位；同一篇文档的不同片段靠它区分） */
  chunk_seq?: number
  section_path?: string | null
  document_version_id?: string
  chunk_id?: string
  page?: number
  line?: number
  end_line?: number
  section?: string
  /** 命中片段文本（检索时快照，用于来源详情展示） */
  snippet?: string
}

/** 运行详情（GET /runs/{id}，按后端原始 snake_case 消费） */
export interface RunNode {
  node_id: string
  attempt: number
  status: string
  duration_ms?: number | null
}

export interface RunTool {
  tool_name: string
  status: string
  latency_ms?: number | null
  summary_text?: string | null
  error_code?: string | null
}

export interface RunCitation {
  doc_id: string
  doc_name?: string
  version?: string
  chunk_seq?: number
  section_path?: string | null
  document_version_id?: string
  chunk_id?: string
}

export interface RunDetails {
  run_id: string
  status: string
  nodes: RunNode[]
  tools: RunTool[]
  citations: RunCitation[]
  fact_card?: FactCard | null
}

export interface CandidateOption {
  index: number
  label: string
  summary: string
}

export interface CandidateSet {
  candidate_set_id: string
  expires_at: string
  options: CandidateOption[]
}

export interface ToolRun {
  tool_name: string
  status: string
  duration_ms: number
  summary: string
}

export type ChatFileStatusDto = 'GENERATING' | 'READY' | 'FAILED' | string

/** 对话文件卡片（生成文件/附件）通用 DTO：后端字段为 snake_case，camelCase 由 client 深度转换。 */
export interface ChatFileDto {
  fileId?: string
  file_id?: string
  id?: string
  name?: string
  filename?: string
  fileName?: string
  file_name?: string
  extension?: string
  mimeType?: string
  mime_type?: string
  contentType?: string
  content_type?: string
  size?: number
  sizeBytes?: number
  size_bytes?: number
  sha256?: string
  status?: ChatFileStatusDto
  state?: string
  phase?: string
  error?: string | null
  errorMessage?: string | null
  error_message?: string | null
  reason?: string | null
  downloadUrl?: string
  download_url?: string
  signedUrl?: string
  signed_url?: string
  presignedUrl?: string
  presigned_url?: string
  downloadPath?: string
  download_path?: string
  url?: string
  expiresAt?: string | null
  expires_at?: string | null
  expiresIn?: number
  expires_in?: number
  messageId?: string
  message_id?: string
  conversationId?: string
  conversation_id?: string
  source?: string
  origin?: string
  artifactId?: string
  artifact_id?: string
  [key: string]: unknown
}

/** GET /api/v1/agent-artifacts/{artifact_id} 产物元数据（Envelope data）。 */
export interface AgentArtifactViewDto {
  artifactId: string
  artifact_id?: string
  name: string
  filename?: string
  extension?: string
  contentType?: string
  content_type?: string
  size: number
  sizeBytes?: number
  size_bytes?: number
  sha256?: string
  downloadUrl?: string
  download_url?: string
}

/** POST /api/v1/agent-artifacts/{artifact_id}/signed-url 返回的临时下载链接。 */
export interface AgentArtifactSignedUrlDto {
  artifactId?: string
  artifact_id?: string
  filename?: string
  url: string
  expiresIn?: number
  expires_in?: number
  expiresAt?: string
  expires_at?: string
}

export type MessagePart =
  | { kind: 'user'; who: string; text: string; attachments?: string[] }
  | { kind: 'tool'; tool: ToolRun }
  | { kind: 'facts'; card: FactCard }
  | { kind: 'ai'; text: string; streaming: boolean; citations: Citation[]; reasoning?: string; reasoningLive?: boolean }
  | { kind: 'files'; files: ChatFileItem[] }
  | { kind: 'candidates'; set: CandidateSet; chosenIndex: number | null; remainMs: number }

export interface ChatMessage {
  id: string
  parts: MessagePart[]
}

/* ---------- 事件详情页 ---------- */
export interface TimelineEntry {
  time: string
  text: string
  sub: string
  state: 'normal' | 'warn' | 'run'
}

export interface EvidenceItem {
  state: 'SUPPORT' | 'MISSING'
  name: string
  meta: string
}

export interface RcaResult {
  conclusion: string
  verdict: string
  evidenceLevel: string
  items: EvidenceItem[]
  rule: string
  analysisRun: string
}

export interface DispositionRow {
  type: string
  ruleCode?: string | null
  conclusion?: string | null
  conclusionCode?: string | null
  status: string
  reason?: string | null
  channels?: Array<Record<string, unknown>> | null
}

export interface EpisodeRow {
  episodeNo: string
  start: string
  end: string
  duration: string
  state: { text: string; tone: 'ok' | 'warn' | 'sev' | 'na' }
  note: string
}

export interface TopologyNode {
  id: string
  name: string
  sub: string
  tone: 'sev' | 'warn' | 'ok' | 'na'
  x: number
  y: number
}

export interface TopologyEdge {
  from: string
  to: string
  hot: boolean
}

export interface IncidentDetail {
  id: string
  title: string
  severity: 'HIGH' | 'MEDIUM' | 'LOW' | 'CRITICAL' | '—'
  status: string
  statusRemain: string
  impact: string
  asset: string
  triggeredAt: string
  timeline: TimelineEntry[]
  rca: RcaResult
  dispositions: DispositionRow[]
  episodes: EpisodeRow[]
  topology: { nodes: TopologyNode[]; edges: TopologyEdge[] }
  reviewNote: string
  auditNote: string
}

export type { ApiError }

/* ============================================================
 * 后端 DTO（camelCase，经 client.ts deserialize 映射自 snake_case 契约）
 * 对接 07-接口契约 §2.0 / §3.x 端点
 * ============================================================ */

export interface PageResult<T> {
  items: T[]
  total: number
  page: number
  pageSize: number
}

/** GET /api/v1/incidents/review-cases（已复核案例下拉项；经 client 映射为 camelCase） */
export interface ReviewCaseDto {
  reviewId: number
  reviewer: string
  actualRootCause: string
  causeCode: string | null
  createdAt: string | null
  incidentId: number
  incidentPublicId: string | null
  bizNo: string | null
  title: string | null
  business: string | null
  environment: string | null
}

export type IncidentSeverity = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW'

/** GET /api/v1/incidents 列表项 */
export interface IncidentListItem {
  /* 后端真实列表字段（snake_case 经 client 转 camelCase） */
  incidentId?: number
  publicId?: string
  bizNo: string
  title: string
  status: string
  business: string | null
  environment?: string | null
  firstAlertAt?: string | null
  recoveredAt?: string | null
  reviewStatus?: string | null
  revision?: number
  /* mock / 旧视图兼容字段（真实列表不再返回，保留避免 mock 报错） */
  id?: string
  severity?: IncidentSeverity
  asset?: string
  occurredAt?: string
}

export interface IncidentEpisodeDto {
  /* 视图/mock 字段（旧） */
  episodeNo?: string
  startedAt?: string
  endedAt?: string | null
  note?: string
  /* 后端真实字段（snake_case 经 client 转 camelCase） */
  incidentAlertId?: number
  episodeId?: number
  publicId?: string
  alertType?: string
  environment?: string | null
  firstTriggeredAt?: string
  lastTriggeredAt?: string
  triggerCount?: number
  jitterCount?: number
  recoveredAt?: string | null
  role?: string
  status: string
}

export interface IncidentReviewDto {
  reviewId?: number
  id?: string
  reviewer: string
  actualRootCause: string
  basis: string | null
  disposalResult: string | null
  createdAt: string
}

/** GET /api/v1/incidents/{id} 详情（后端真实字段 + mock 兼容字段均可选） */
export interface IncidentRecordDto {
  /* mock / 旧视图字段 */
  id?: string
  severity?: IncidentSeverity
  statusRemain?: string
  asset?: string
  impact?: string
  occurredAt?: string
  expectedRevision?: number
  /* 后端真实字段 */
  incidentId?: number
  publicId?: string
  bizNo: string
  title: string
  status: string
  revision?: number
  evidenceRevision?: number
  reviewStatus?: string
  business?: string | null
  environment?: string | null
  firstAlertAt?: string | null
  recoveredAt?: string | null
  parentIncidentId?: string | null
  splitChildren?: Array<{
    public_id?: string
    biz_no?: string
    status?: string
    revision?: number
  }>
  episodes: IncidentEpisodeDto[]
  reviews: IncidentReviewDto[]
  /** M4-55：处置记录（最近一次分析的规则动作执行结果），响应已转 camelCase */
  dispositions?: DispositionRow[]
}

/** POST /api/v1/incidents/{id}/split 请求体（incident_alert_ids 为关联行 ID） */
export interface IncidentSplitBody {
  incidentAlertIds: number[]
  reason: string
  expectedRevision: number
}

/** POST /api/v1/incidents/{id}/merge 请求体（target 可为数字 ID / public_id / biz_no） */
export interface IncidentMergeBody {
  targetIncidentId: string
  reason: string
  expectedRevision: number
}

/** GET /api/v1/incidents 列表行的真实形状（合并目标选择用） */
export interface IncidentListRowDto {
  incidentId: number
  publicId: string
  bizNo: string
  status: string
  revision: number
  evidenceRevision: number
  reviewStatus: string
  business: string | null
  environment: string | null
  title: string
  firstAlertAt: string | null
  recoveredAt: string | null
  clusterFingerprint: string | null
}

/** POST /api/v1/incidents/{id}/reviews 请求体 */
export interface ReviewSubmitBody {
  actualRootCause: string
  basis: string
  disposalResult: string
  expectedRevision: number
}

/** 通知渠道（GET /api/v1/notify-channels；规则动作 notify 的投递目标） */
export interface NotifyChannelDto {
  channel_id: number
  public_id: string
  code: string
  name: string
  type: string
  url: string
  headers: Record<string, string>
  secret_ref: number | null
  enabled: boolean
  revision: number
  created_at: string | null
  updated_at: string | null
}

export interface NotifyChannelBody {
  code: string
  name: string
  url: string
  headers?: Record<string, string> | null
  secret_ref?: number | null
  enabled?: boolean
}

export interface NotifyChannelPatchBody {
  name?: string
  url?: string
  headers?: Record<string, string> | null
  secret_ref?: number | null
  enabled?: boolean
  expected_revision: number
}

/** 上游接入来源（GET /api/v1/alert-sources；外部推送告警的身份与限额） */
export interface AlertSourceDto {
  sourceId: number
  publicId: string
  code: string
  name: string
  sourceType: string
  status: string
  rateLimitPerMin: number
  revision: number
  tokenMasked: string
  lastReceiveAt: string | null
  received24h: number
  openEpisodes: number
  createdAt: string | null
  updatedAt: string | null
  ingestPath: string
  /** 只在新建/轮换后返回一次 */
  token?: string
}

export interface AlertSourceBody {
  code: string
  name: string
  sourceType?: string
  rateLimitPerMin?: number
}

export interface AlertSourcePatchBody {
  name?: string
  status?: string
  rateLimitPerMin?: number
  expectedRevision: number
}

export type JobStatus = 'PENDING' | 'RUNNING' | 'SUCCESS' | 'FAILED' | 'CANCELED'

/** GET /api/v1/jobs 任务项 */
/** 任务（后端 job 表投影：GET /jobs 列表 + GET /jobs/{id} 详情） */
export interface JobDto {
  jobId: number
  publicId?: string | null
  createdBy?: string | null
  type: string
  status: JobStatus
  queue?: string | null
  businessKey?: string | null
  attempts?: number
  maxAttempts?: number
  errorSummary?: string | null
  startedAt?: string | null
  finishedAt?: string | null
  createdAt: string
  /** 软删除标记（M4-63）：有值表示已删除，可在「已删除」视图恢复 */
  deletedAt?: string | null
  deletedBy?: string | null
  revision: number
}

/** POST /api/v1/jobs/{id}/reconcile 请求体 */
export interface JobReconcileBody {
  expectedRevision: number
  conclusion: string
  basis: string
}

/* ---------- M3-01 数据源 ---------- */
export type DatasourceType = 'TABLE' | 'HTTP' | 'OBJECT'

export interface DatasourceDto {
  datasourceId: number
  publicId: string
  name: string
  type: DatasourceType
  paramsJson: Record<string, unknown>
  credentialRef: number | null
  egressPurpose: string
  status: 'ACTIVE' | 'DISABLED'
  lastTestAt: string | null
  lastTestResult: string | null
  revision: number
}

export interface DatasourceCreateBody {
  name: string
  type: DatasourceType
  paramsJson: Record<string, unknown>
  credentialRef?: number | null
  egressPurpose?: string
}

export interface DatasourcePatchBody {
  name?: string
  paramsJson?: Record<string, unknown>
  credentialRef?: number | null
  egressPurpose?: string
  status?: 'ACTIVE' | 'DISABLED'
  expectedRevision: number
}

/** 存前试连（POST /api/v1/datasources/test）：不落库、不写 last_test_* */
export interface DatasourceTestBody {
  type: DatasourceType
  paramsJson: Record<string, unknown>
  credentialRef?: number | null
  egressPurpose?: string
}

export interface DatasourceTestResult {
  ok: boolean
  latencyMs: number
  message: string
}

/** 出站策略选项（GET /api/v1/datasources/egress-options） */
export interface EgressOption {
  value: string
  label: string
  description: string
  privateNetworks: string[]
  publicOnly: boolean
  isDefault: boolean
}

/* ---------- 密钥库凭据（POST /api/v1/credentials） ---------- */
export interface CredentialCreateBody {
  name: string
  secret: string
  credType?: string
  ownerModule?: string
}

export interface CredentialCreateResult {
  credentialId: number
  refKey: string
  credType: string
}

export interface CredentialDto {
  credentialId: number
  refKey: string
  name: string
  credType: string
  ownerModule: string | null
  expiresAt: string | null
  rotatedAt: string | null
  expired: boolean
}

export interface PreviewResultDto {
  datasourceId: number
  columns: string[]
  rows: Record<string, unknown>[]
  rowCount: number
}

export interface SyncCursorJson {
  cursor?: Record<string, unknown>
  digest?: string
  lastRowCount?: number
}

export interface SyncStateDto {
  datasourceId: number
  streamKey: string
  cursorJson: SyncCursorJson
  revision: number
  lastSuccessAt: string | null
}

export interface SyncResultDto {
  datasourceId: number
  streamKey: string
  mode: 'KEYSET' | 'FULL'
  rowsSampled: number
  cursorBefore: Record<string, unknown>
  nextCursor: Record<string, unknown>
  advanced: boolean
  changed: boolean
  revision: number
  lastSuccessAt: string | null
  durationMs: number
}

/* ---------- M3-02 规则工作台（raw: true，保持 body 内 snake_case 原样） ---------- */
export interface RuleVersionRowDto {
  rule_version_id: number
  code: string
  version: number
  status: 'DRAFT' | 'PUBLISHED' | 'DISABLED'
  priority: number
  revision: number
  published_at: string | null
  created_at: string | null
}

/** GET /rules/rule-sets（raw snake_case） */
export interface RuleSetDto {
  rule_set_id: number
  name: string
  description: string | null
  revision: number
  version_count: number
}

export interface RuleVersionDetailDto {
  rule_version_id: number
  code: string
  version: number
  status: string
  body: Record<string, unknown>
  revision: number
}

/* ---------- M4-15 规则可视化字段目录（raw: true，键保持 snake_case） ---------- */
export type RuleDslFieldType =
  | 'string'
  | 'integer'
  | 'number'
  | 'boolean'
  | 'enum'
  | 'string_list'
  | 'number_or_range'
  | 'object'
  | 'any'

export interface RuleDslFieldDto {
  key: string
  label: string
  type: RuleDslFieldType
  required: boolean
  options?: string[]
  min?: number
  max?: number
  min_items?: number
  max_items?: number
  pattern?: string
}

export interface RuleDslSectionDto {
  section: string
  title: string
  fields: RuleDslFieldDto[]
}

export interface RuleDslConditionKindDto {
  kind: 'metric' | 'alert_type' | 'asset_attr'
  label: string
  fields: RuleDslFieldDto[]
}

export interface RuleDslSchemaDto {
  schema_version: string
  combinators: string[]
  sections: RuleDslSectionDto[]
  condition_kinds: RuleDslConditionKindDto[]
  enums: Record<string, string[]>
  implemented: Record<string, string[]>
  limits: { topology_max_depth: number; condition_min_items: number }
  default_draft: Record<string, unknown>
}

export interface RuleValidationIssueDto {
  code: string
  path: string
  message: string
  severity?: string
}

export interface RuleDraftSavedDto {
  rule_version_id: number
  version: number
  status: string
  validation_issues: RuleValidationIssueDto[]
  imported?: boolean
}

export interface RuleReplayDto {
  rule_version_id: number
  code: string
  version: number
  window: { start: string; end: string; asset_id: number | null }
  verdict: 'TRUE' | 'FALSE' | 'UNKNOWN'
  condition_details: Array<Record<string, unknown>>
  missing_evidence: Array<Record<string, unknown>>
  conclusion: string
  create_ticket_intent: boolean
  notify_intent?: boolean
  analysis_intent?: boolean
  differs_from_baseline: boolean
}

/* ---------- M3-03 图谱构建（五 Tab） ---------- */
export interface GraphBuildDto {
  buildId: number
  publicId: string
  bizNo: string | null
  status: string
  projection: string
  nodeCount: number
  edgeCount: number
  revision: number
  orphanFlag: boolean
  validateReportJson: Record<string, unknown> | null
  publishedAt: string | null
  supersededAt: string | null
  createdAt: string | null
  createdBy: string
}

export interface TopologyPreviewAssetDto {
  externalKey: string
  environment: string
  assetType: string
  name: string
  sourceType: string
  business: string | null
  objectId: number
}

export interface TopologyPreviewRelationDto {
  from: string
  to: string
  type: string
  environment: string
  faultPropagate: boolean
  valid: boolean
}

export interface TopologyPreviewDto {
  assets: TopologyPreviewAssetDto[]
  relations: TopologyPreviewRelationDto[]
  summary: {
    assetCount: number
    relationCount: number
    issueCount: number
  }
  issues: Array<{ code: string; path: string; message: string }>
  readyToBuild: boolean
}

/* ---------- M4-21 图谱关系接入（库表/接口 → 关系） ---------- */
export interface GraphRelationSourceDto {
  relationSourceId: number
  publicId: string
  name: string
  datasourceId: number
  kind: 'TABLE' | 'HTTP'
  configJson: Record<string, unknown>
  mappingJson: Record<string, unknown>
  status: string
  revision: number
  createdAt: string | null
  createdBy: string
  updatedAt: string | null
  updatedBy: string
}

export interface GraphRelationSourceBody {
  name: string
  datasourceId: number
  configJson: Record<string, unknown>
  mappingJson: Record<string, unknown>
  status?: string
}

export interface GraphRelationAssetDto {
  externalKey: string
  assetType: string
  name: string
  sourceType: string
  environment: string
  objectId: number
}

export interface GraphRelationPreviewDto {
  relationSourceId: number
  name: string
  kind: string
  datasourceId: number
  columns: string[]
  sampleRows: Array<Record<string, unknown>>
  assets: GraphRelationAssetDto[]
  relations: Array<{ type: string; from: string; to: string; environment: string }>
  summary: {
    rowsRead: number
    assetCount: number
    relationCount: number
    skippedRows: number
    duplicateRelations: number
    issueCount: number
  }
  issues: Array<{ code: string; path: string; message: string; level?: string }>
  readyToBuild: boolean
}

export interface DatasourceTablesDto {
  datasourceId: number
  driver: string
  tables: Array<{ schema: string; name: string }>
}

export interface DatasourceColumnsDto {
  datasourceId: number
  schema: string
  table: string
  columns: Array<{ name: string; type: string; nullable: boolean }>
}

export interface GraphNodeDto {
  assetId: number
  assetType: string
  name: string | null
  environment: string | null
}

export interface GraphEdgeDto {
  fromAssetId: number
  toAssetId: number
  relType: string
  faultPropagate: boolean
}

export interface GraphViewDto {
  buildId: number | null
  nodes: GraphNodeDto[]
  edges: GraphEdgeDto[]
  nodeCount: number
  edgeCount: number
  truncated: boolean
}

/* ---------- M3-04 知识库 / 案例入库 ---------- */
export interface KnowledgeDocumentRowDto {
  docId: number
  publicId: string
  title: string
  docType: string
  docStatus: 'ACTIVE' | 'DISABLED'
  docVersionId: number
  version: number
  versionStatus: string
  processStep: string | null
  errorSummary: string | null
  publishedAt: string | null
  /** 所属知识库（knowledge_set）id 列表 */
  ksIds?: number[]
}

/** 分段配置（GET/PUT /knowledge/documents/{id}/chunk-config） */export interface ChunkConfigDto {
  mode: 'GENERAL' | 'PARENT_CHILD' | 'HEADING' | 'SEMANTIC' | 'QA'
  separatorPreset: string
  separator: string
  chunkSize: number
  overlap: number
  parentSize: number
}

export interface ChunkOptionsDto {
  modes: { value: string; label: string; description: string }[]
  separatorPresets: { value: string; label: string; separator: string }[]
  defaults: ChunkConfigDto
  limits: {
    chunkSizeMin: number
    chunkSizeMax: number
    overlapMaxRatio: number
    separatorMaxLength: number
  }
}

export interface PipelineModeRuntimeFallbackDto {
  type?: 'mode_runtime_fallback' | 'chunk_adjustment' | string
  fromMode?: string | null
  from_mode?: string | null
  toMode?: string | null
  to_mode?: string | null
  reason?: string | null
  [key: string]: unknown
}

export interface PipelineCleanConfigBindingDto {
  source?: string | null
  pipelineId?: number | null
  pipeline_id?: number | null
  requestedStrategy?: string | null
  requested_strategy?: string | null
  strategyId?: number | null
  strategy_id?: number | null
  effectiveStrategy?: string | null
  effective_strategy?: string | null
  fallback?: boolean
  reason?: string | null
  resolvedAt?: string | null
  resolved_at?: string | null
  [key: string]: unknown
}

export interface ChunkConfigDetailDto {
  docVersionId: number
  status: string
  chunkConfig: ChunkConfigDto
  chunkTotal: number
  parentChunks: number
  childChunks: number
  /** v3 手工上传路径运行时模式回退记录（parse_meta_json.chunk_adjustment） */
  chunkAdjustment?: PipelineModeRuntimeFallbackDto | null
  chunk_adjustment?: PipelineModeRuntimeFallbackDto | null
}

/** 清洗结果回看（GET /knowledge/documents/{id}/clean-result） */
export interface CleanResultSectionDto {
  sectionPath: string
  pageNo: number | null
  chars: number
  text: string
}

export interface CleanResultDto {
  docVersionId: number
  status: string
  /** snapshot=本次入库保存的清洗快照；chunks=旧文档由父段拼接 */
  source: 'snapshot' | 'chunks'
  strategy: string
  strategyId: number | null
  stepSummary: string
  /** 每步执行留痕（做了什么/LLM 调了几次模型） */
  stepTrace?: string[] | null
  /** 解析后、清洗前的字符数；旧文档无快照时为 null */
  rawChars: number | null
  cleanChars: number
  sectionCount: number
  warnings: string[]
  /** v3 清洗策略绑定/回退审计（parse_meta_json.clean_config_binding），可能仅在 clean-result 或 clean-config 返回 */
  cleanConfigBinding?: PipelineCleanConfigBindingDto | null
  clean_config_binding?: PipelineCleanConfigBindingDto | null
  /** 正文超过快照上限被截断（检索仍使用完整分段） */
  truncated: boolean
  savedAt: string | null
  sections: CleanResultSectionDto[]
  chunkTotal: number
  note?: string
}

/* ---------- 知识加工策略（M4-39）：清洗 / 语义分段 ---------- */
export type CleanStepType =
  | 'NORMALIZE'
  | 'HTML_MD'
  | 'EXCLUDE_LINES'
  | 'REGEX_REPLACE'
  | 'SPLIT_SEPARATOR'
  | 'LLM_CLEAN'
  | 'LLM_SPLIT'
  | 'OCR'

export interface CleanStepDto {
  type: CleanStepType
  /** EXCLUDE_LINES：整行排除的正则清单 */
  patterns?: string[]
  /** REGEX_REPLACE */
  pattern?: string
  replacement?: string
  isRegex?: boolean
  /** SPLIT_SEPARATOR：自定义分隔符（真实换行/制表符） */
  separator?: string
  keepSeparator?: boolean
  /** LLM_CLEAN / LLM_SPLIT：null=平台默认对话路由 */
  routeKey?: string | null
  instruction?: string
  /** LLM 步骤完整提示词（可自定义，空=后端默认） */
  systemPrompt?: string
  promptTemplate?: string
  /** LLM_CLEAN 单次送入模型的最大字符数 */
  maxChars?: number
  /** LLM_SPLIT 目标语义段长度 */
  targetChars?: number
  /** OCR：null=平台默认 OCR 路由（需先在模型配置登记 OCR 模型） */
  lang?: string
  mode?: 'AUTO' | 'FORCE'
  backend?: 'AUTO' | 'MINERU' | 'PADDLE' | 'GENERIC'
  /** OCR 自动模式：页面文本少于该字数视为扫描页 */
  minChars?: number
}

export interface CleanStrategyDto {
  cleanStrategyId: number
  publicId: string
  name: string
  description: string | null
  steps: CleanStepDto[]
  stepSummary: string
  llmFailurePolicy: string
  status: string
  revision: number
  createdAt?: string | null
  createdBy?: string | null
  updatedAt?: string | null
  updatedBy?: string | null
}

export interface CleanStepTypeOptionDto {
  type: string
  label: string
  description: string
  disabled: boolean
  /** SPLIT_SEPARATOR */
  separatorPresets?: { value: string; label: string }[]
  /** LLM 步骤默认提示词（可编辑、可恢复） */
  defaultSystemPrompt?: string
  defaultPromptTemplate?: string
  promptVariables?: string[]
  /** OCR 步骤参数选项 */
  ocrLangs?: { value: string; label: string }[]
  ocrModes?: { value: string; label: string; desc: string }[]
  ocrBackends?: { value: string; label: string }[]
}

export interface CleanModelRouteOptionDto {
  routeKey: string | null
  label: string
  modelName: string | null
  provider: string | null
}

export interface CleanStrategyOptionsDto {
  stepTypes: CleanStepTypeOptionDto[]
  separatorPresets: { value: string; label: string }[]
  modelRoutes: CleanModelRouteOptionDto[]
  /** OCR 能力路由（未配置时为平台默认占位） */
  ocrRoutes: CleanModelRouteOptionDto[]
  llmFailurePolicies: { value: string; label: string; desc: string }[]
}

export interface CleanPreviewTraceDto {
  type: string
  label: string
  durationMs: number
  charsBefore: number
  charsAfter: number
  sectionCount: number
  warnings: string[]
}

export interface CleanPreviewDto {
  before: string
  after: string
  charsBefore: number
  charsAfter: number
  sectionCount: number
  sections: { sectionPath: string; chars: number; preview: string }[]
  trace: CleanPreviewTraceDto[]
  warnings: string[]
}

/** GET /knowledge/documents/{id}/chunks 单条分段 */
export interface KnowledgeChunkDto {
  chunkId: number
  docVersionId: number
  seq: number
  pageNo: number | null
  parentChunkId: number | null
  kind: 'PARENT' | 'CHILD'
  sectionPath: string | null
  content: string
  chars: number
  tokenCount: number | null
  vectorState: string | null
  updatedAt: string | null
}

export interface KnowledgeChunkPageDto {
  docVersionId: number
  versionStatus: string
  page: number
  pageSize: number
  total: number
  items: KnowledgeChunkDto[]
}

/** grouped=true：父段分组（父段下挂子段树） */
export interface KnowledgeChunkGroupDto extends KnowledgeChunkDto {
  childTotal: number
  children: KnowledgeChunkDto[]
}

export interface KnowledgeChunkGroupPageDto {
  docVersionId: number
  versionStatus: string
  page: number
  pageSize: number
  total: number
  groups: KnowledgeChunkGroupDto[]
}

/** POST /knowledge/search 命中片段 */
export interface KnowledgeSearchItemDto {
  chunkId: number
  versionId: number
  parentChunkId: number | null
  rrfScore: number
  rrfScoreBeforeRerank?: number | null
  rerankScore?: number | null
  channels: string[]
  content: string
  truncated: boolean
}

/** POST /knowledge/search 引用 */
export interface KnowledgeCitationDto {
  docId: number
  docName: string
  version: number
  chunkSeq: number
  sectionPath: string | null
  snippet: string
  documentVersionId: number
  chunkId: number
}

export interface KnowledgeSearchResultDto {
  query: string
  items: KnowledgeSearchItemDto[]
  citations: KnowledgeCitationDto[]
  degraded: string[]
  debug?: Record<string, unknown>
  total: number
}

/** GET /knowledge/vector-index/status（M4-58 BM25 索引诊断） */
export interface VectorIndexStatusDto {
  collection: string | null
  exists: boolean
  bm25Ready: boolean
  bm25Enabled: boolean
  bm25DropRatioSearch: number
  dim: number | null
  rows: number
  dbChunks: number
  dbVersions: number
  drift: boolean
  fields: string[]
  indexes: string[]
  reason?: string
}

export interface KnowledgeSetDto {
  ksId: number
  publicId: string
  name: string
  /** 知识库分类名称快照（字典项名称），空表示未分类 */
  category?: string | null
  /** 分类字典 ID（M4-64）；新建/编辑时按它提交 */
  categoryId?: number | null
  status: string
  revision: number
  retrieverConfig?: Record<string, unknown>
  memberCount?: number
  documentCount?: number
  assistantRefCount?: number
  createdAt?: string | null
  updatedAt?: string | null
  members?: KnowledgeSetMemberDto[]
}

export interface KnowledgeCategoryDto {
  categoryId: number
  name: string
  sortOrder: number
  status: string
  /** 引用该分类的知识库数量；>0 时不允许删除 */
  ksCount: number
  createdAt?: string | null
  updatedAt?: string | null
}

export interface KnowledgeSetMemberDto {
  memberId: number
  ksId: number
  documentVersionId: number
  status: string
  docId: number
  docPublicId: string
  title: string
  docType: string
  docStatus: string
  version: number
  versionStatus: string
  publishedAt: string | null
}

export interface KnowledgeSetPolicyFieldDto {
  key: string
  type: 'int' | 'float' | 'bool'
  default: number | boolean
  min: number | null
  max: number | null
}

/* ---------- 服务授权 ---------- */
export interface ServiceAuthUserDto {
  userId: number
  username: string
  displayName: string | null
  status: string
  roles: string[]
}

export interface ServiceAuthRoleDto {
  roleId: number
  code: string
  name: string
  status: string
}

export interface ServiceAuthDimensionDto {
  grantDim: string
  resourceType: string
  label: string
  enforced: boolean
  note: string
}

export interface ServiceAuthCatalogDto {
  subjects: {
    users: ServiceAuthUserDto[]
    roles: ServiceAuthRoleDto[]
  }
  resources: {
    datasources: { datasourceId: number; name: string; status: string }[]
    assets: { assetId: string; name: string }[]
    knowledgeSets: {
      ksId: number
      name: string
      status: string
      category?: string | null
      categoryId?: number | null
    }[]
    toolSets: {
      toolSetId: number
      name: string
      status: string
      tools: string[]
    }[]
    assistants: {
      configId: number
      name: string
      status: string
    }[]
  }
  dimensions: ServiceAuthDimensionDto[]
}

export interface ServiceAuthSubjectDto {
  subjectType: 'USER' | 'ROLE'
  subjectId: number
  subjectName: string
  grantCount: number
  knowledgeSetCount: number
  toolSetCount: number
  assistantCount: number
  updatedAt: string | null
}

export interface ServiceAuthDetailDto {
  datasourceIds: number[]
  assetIds: string[]
  wildcardTypes?: string[]
  subjectType: 'USER' | 'ROLE'
  subjectId: number
  subjectName: string
  knowledgeSets: {
    ksId: number
    name: string
    status: string
    category?: string | null
    categoryId?: number | null
  }[]
  toolSets: { toolSetId: number; name: string; status: string }[]
  assistants: { configId: number; name: string; status: string }[]
  grantCount: number
}

export interface ServiceAuthSaveResultDto {
  subjectType: string
  subjectId: number
  added: number
  revoked: number
  kept: number
  changed: boolean
  authorization: ServiceAuthDetailDto
}

export interface CaseIngestResultDto {
  docId: number
  docPublicId: string
  docVersionId: number
  version?: number
  status: string
  externalRef: string
}

/* ---------- M3-05 配置拆六类对象（raw: true，snake_case 契约原样） ---------- */
export interface AssistantConfigDto {
  config_id: number
  public_id: string
  name: string
  capability_routes: Record<string, string>
  knowledge_set_ids: number[]
  rule_set_id: number | null
  tool_set_id: number | null
  tool_enabled: Record<string, unknown>
  prompt_template_ref: string | null
  prompt_overrides: Record<string, string> | null
  conversation_policy: ConversationPolicyDto
  status: 'DRAFT' | 'PUBLISHED' | 'DISABLED'
  revision: number
}

/* ---- M4-13 对话策略 ---- */
export interface ConversationSummaryDto {
  conversationId: string
  title: string
  messageCount: number
  createdAt: string
  lastActiveAt: string | null
}

export interface ConversationMessageDto {
  messageId?: string
  role: 'user' | 'assistant'
  content: string
  citations?: Citation[]
  createdAt?: string
  files?: ChatFileDto[]
  generatedFiles?: ChatFileDto[]
  generated_files?: ChatFileDto[]
  attachments?: ChatFileDto[]
  artifacts?: ChatFileDto[]
  /** Item69：后端最终消息/历史失败降级结果（ok:false 时只显示内联正文，不渲染失败卡片）。 */
  artifact_result?: { ok?: boolean; rounds?: number; error?: string }
}

export interface ConversationPolicyDto {
  memory_enabled: boolean
  long_term_memory_enabled: boolean
  short_term_window: number
  context_token_budget: number
  summary_enabled: boolean
  summary_trigger_rounds: number
  summary_keep_rounds: number
  retention_days: number
}

export interface ConversationPolicyFieldDto {
  key: keyof ConversationPolicyDto
  label: string
  group: string
  type: 'boolean' | 'integer'
  default: boolean | number
  min?: number
  max?: number
  session_override: boolean
  enforced?: boolean
  description: string
}

export interface ConversationPolicySchemaDto {
  version: string
  defaults: ConversationPolicyDto
  fields: ConversationPolicyFieldDto[]
  session_override_fields: string[]
  layers: { name: string; storage: string; versioned: boolean; description: string }[]
}

export interface ConversationPolicySourcesDto {
  assistant: 'ACTIVE_RELEASE' | 'BUILTIN_DEFAULT'
  assistant_ref: {
    public_id: string
    name: string
    release_version: number | null
  } | null
  session_override_keys: string[]
}

export interface ConversationPolicyViewDto {
  conversation_id: string
  policy: ConversationPolicyDto
  assistant_default: ConversationPolicyDto
  overrides: Partial<ConversationPolicyDto>
  sources: ConversationPolicySourcesDto
  state_revision: number
}

/* ---- M4-17 长期偏好（用户显式设置） ---- */
export interface UserPreferenceDto {
  key: string
  value: Record<string, unknown>
  revision: number
  created_at: string | null
  updated_at: string | null
}

export interface AssistantConfigSaveBody {
  name: string
  capability_routes: Record<string, string>
  knowledge_set_ids: number[]
  rule_set_id: number | null
  tool_set_id: number | null
  tool_enabled: Record<string, unknown>
  prompt_template_ref?: string | null
  prompt_overrides?: Record<string, string> | null
  conversation_policy?: ConversationPolicyDto | null
  config_id?: number | null
  expected_revision?: number | null
}

export interface AssistantPublishResultDto extends AssistantConfigDto {
  release: { release_id: number; public_id: string; version: number; status: string }
}

/* ---- 全局智能体自主查询策略（GET/PUT /assistant/free-query-policy，raw snake_case） ---- */
export interface FreeQueryPolicyDto {
  enabled: boolean
  blocked_tables: string[]
  max_rows: number
  timeout_s: number
  revision: number
  updated_at: string | null
  updated_by: string | null
}

export interface FreeQueryPolicySaveBody {
  enabled: boolean
  blocked_tables: string[]
  max_rows: number
  timeout_s: number
  expected_revision: number
}

/* ---------- 知识流水线（knowledge pipeline）：模板 / 选项 / 运行与决策 ---------- */
export interface PipelineModelRouteOptionDto {
  routeKey: string | null
  label: string
  modelName?: string | null
  provider?: string | null
}

export interface PipelineBoundsDto {
  chunkSizeMin: number
  chunkSizeMax: number
  overlapMaxRatio: number
  parentSizeMin: number
  parentSizeMax: number
  separatorMaxLength: number
}

export interface PipelineCleanRuleDto {
  pattern: string
  replacement?: string | null
  isRegex?: boolean
}

export interface PipelineCleanConfigDto {
  strategy: string
  strategyId?: number | null
  strategyName?: string | null
  steps?: unknown[] | null
  stepSummary?: string | null
  customRules?: PipelineCleanRuleDto[] | null
  excludePatterns?: string[] | null
  llmFailurePolicy?: string | null
  [key: string]: unknown
}

export interface PipelineCleanStrategyLibraryDto {
  id: number
  name: string
  description?: string | null
  stepSummary?: string | null
  status?: string
  revision?: number | null
  [key: string]: unknown
}

export interface PipelineCleanStrategyOptionDto {
  value: string
  label: string
  desc?: string | null
}

export interface PipelinePolicyDto {
  /** v3 策略结构版本，模板读写固定为 2 */
  policySchemaVersion?: number | null
  policy_schema_version?: number | null
  defaultMode: string
  defaultSeparatorPreset: string
  defaultSeparator: string
  defaultChunkSize: number
  defaultOverlap: number
  defaultParentSize: number
  llmFailurePolicy: string
  bounds: PipelineBoundsDto
  cleanConfig?: PipelineCleanConfigDto | null
  allowedModes?: string[] | null
  [key: string]: unknown
}

export interface PipelineCleanStrategyOptionsDto {
  builtin?: PipelineCleanStrategyOptionDto[] | null
  strategies?: PipelineCleanStrategyLibraryDto[] | null
  default?: PipelineCleanConfigDto | null
}

export interface PipelineDto {
  pipelineId: number
  publicId?: string
  name: string
  description?: string | null
  modelRouteKey?: string | null
  enabled: boolean
  /** 默认模板：只上传文档（不传 pipeline_id）且无显式配置时自动使用 */
  isDefault?: boolean
  status?: string
  policy?: PipelinePolicyDto | Record<string, unknown> | null
  policyJson?: PipelinePolicyDto | Record<string, unknown> | null
  revision: number
  createdAt?: string | null
  createdBy?: string | null
  updatedAt?: string | null
  updatedBy?: string | null
}

export interface PipelineSaveBody {
  name: string
  description: string | null
  modelRouteKey: string | null
  enabled: boolean
  isDefault?: boolean
  policy: PipelinePolicyDto
  /** 兼容：部分后端入口接受顶层 clean_config 绑定，与 policy.cleanConfig 二选一 */
  cleanConfig?: PipelineCleanConfigDto | null
  expectedRevision?: number
}

export interface PipelineFailurePolicyOptionDto {
  value: string
  label: string
  desc?: string | null
}

export interface PipelineOptionsDto {
  modelRoutes?: PipelineModelRouteOptionDto[]
  defaults?: Partial<PipelinePolicyDto> | null
  bounds?: Partial<PipelineBoundsDto> | null
  limits?: Partial<PipelineBoundsDto> | null
  failurePolicies?: PipelineFailurePolicyOptionDto[] | null
  llmFailurePolicies?: PipelineFailurePolicyOptionDto[] | null
  modes?: { value: string; label: string; description?: string | null }[] | null
  allowedModes?: string[] | null
  separatorPresets?: { value: string; label: string; separator?: string | null }[] | null
  cleanStrategies?: PipelineCleanStrategyLibraryDto[] | PipelineCleanStrategyOptionsDto | null
  cleanStrategyOptions?: PipelineCleanStrategyOptionDto[] | null
  defaultCleanStrategy?: string | null
  cleanConfig?: PipelineCleanConfigDto | null
  /** v3 options 默认清洗配置（clean_config_default） */
  cleanConfigDefault?: PipelineCleanConfigDto | string | null
  clean_config_default?: PipelineCleanConfigDto | string | null
  policySchemaVersion?: number | null
  policy_schema_version?: number | null
  clean?: Record<string, unknown> | null
  [key: string]: unknown
}

export interface PipelineAppliedConfigDto {
  mode: string
  separatorPreset: string
  separator: string
  chunkSize: number
  overlap: number
  parentSize: number
  cleanConfig?: PipelineCleanConfigDto | null
  requestedMode?: string | null
  [key: string]: unknown
}

export interface PipelineDecisionDto {
  source?: string | null
  fallback?: boolean
  fallbackReason?: string | null
  modelRouteKey?: string | null
  modelName?: string | null
  model?: string | null
  provider?: string | null
  configId?: number | null
  mode?: string
  requestedMode?: string | null
  requestedConfig?: Record<string, unknown> | null
  separatorPreset?: string
  separator?: string
  chunkSize?: number
  overlap?: number
  parentSize?: number
  reason?: string | null
  confidence?: number | null
  /** v3 调整记录：含 {type:'mode_runtime_fallback',from_mode,to_mode,reason} */
  adjustments?: (string | PipelineModeRuntimeFallbackDto)[] | null
  tokens?: number | null
  promptTokens?: number | null
  completionTokens?: number | null
  latencyMs?: number | null
  appliedConfig?: Partial<PipelineAppliedConfigDto> | null
  cleanConfig?: PipelineCleanConfigDto | null
  cleanFallbackReason?: string | null
  evidence?: unknown
  promptVersion?: string | null
  [key: string]: unknown
}

export interface PipelineRunDto {
  runId: number
  publicId?: string
  pipelineId: number
  pipelineName?: string | null
  documentId: number
  docVersionId: number
  jobId?: number | null
  status: string
  stage: string
  modelRouteKey?: string | null
  decision?: PipelineDecisionDto | Record<string, unknown> | null
  decisionJson?: PipelineDecisionDto | Record<string, unknown> | string | null
  cleanConfig?: PipelineCleanConfigDto | null
  cleanConfigBinding?: PipelineCleanConfigBindingDto | null
  chunkAdjustment?: PipelineModeRuntimeFallbackDto | null
  chunk_adjustment?: PipelineModeRuntimeFallbackDto | null
  policySchemaVersion?: number | null
  errorCode?: string | null
  errorSummary?: string | null
  startedAt?: string | null
  finishedAt?: string | null
  revision?: number
  docTitle?: string | null
  documentTitle?: string | null
  filename?: string | null
  createdAt?: string | null
  updatedAt?: string | null
  [key: string]: unknown
}

export interface ToolSetDto {
  tool_set_id: number
  public_id: string
  name: string
  tools: string[]
  status: 'ACTIVE' | 'DISABLED'
  revision: number
}

export interface ReleaseRowDto {
  release_id: number
  public_id: string
  version: number
  status: string
  is_active: boolean
  published_at: string | null
  published_by: string | null
  created_at: string | null
}

export interface AssistantRollbackResultDto extends AssistantConfigDto {
  rollback: {
    object_type: string
    object_ref: string
    active_release_id: number
    previous_release_id: number
    operation_type: string
    activated_at: string
  }
}

/* ---- M3-09 报表（raw snake_case 契约） ---- */
export interface ReportMetricDto {
  metric_id: number
  public_id: string
  code: string
  name: string
  description: string | null
  unit: string
  formula: Record<string, unknown>
  status: string
  revision: number
}

export interface ReportResultDto {
  code: string
  name: string
  description: string | null
  unit: string
  revision: number
  formula: Record<string, unknown>
  window: {
    start: string
    end: string
    business: string | null
    environment: string | null
  }
  generated_at: string
  cached: boolean
  value: number | null
  samples: number
  denominator: number | null
  rows: Array<Record<string, unknown>>
  notes: string[]
  [key: string]: unknown
}

/* ---------- M4-14 Neo4j 连接管理（camelCase 边界） ---------- */
export interface GraphConnectionTestResult {
  uri?: string
  database?: string | null
  ok: boolean
  latencyMs: number
  error: string | null
}

export interface GraphConnectionDto {
  connectionId: number
  publicId: string
  name: string
  uri: string
  username: string
  database: string | null
  defaultBuildId: number | null
  isDefault: boolean
  status: 'ACTIVE' | 'DISABLED'
  credentialConfigured: boolean
  lastTestAt: string | null
  lastTestOk: boolean | null
  lastTestError: string | null
  lastTestLatencyMs: number | null
  revision: number
}

export interface GraphConnectionCreateBody {
  name: string
  uri: string
  username?: string
  password?: string
  credentialRef?: string
  database?: string | null
  defaultBuildId?: number | null
  makeDefault?: boolean
}

export interface GraphConnectionPatchBody {
  name?: string
  uri?: string
  username?: string
  password?: string
  credentialRef?: string
  database?: string | null
  defaultBuildId?: number | null
  status?: 'ACTIVE' | 'DISABLED'
  expectedRevision: number
}

export interface GraphConnectionProbeBody {
  uri: string
  username?: string
  password?: string
  credentialRef?: string
  database?: string | null
}

/* ---------- 风险预测（M4-05 前端） ---------- */

/** GET /metrics/definitions */
export interface MetricDefinitionDto {
  metricId: number
  name: string
  displayName: string | null
  unit: string
  samplePeriodS: number
  sourceType: string
  aggregation: string
  missingPolicy: string
  enabled: boolean
}

/** 指标配置的对象范围：显式对象 ID 或按环境/业务圈选（都不填＝全部对象） */
export interface RiskAssetScope {
  assetIds?: number[]
  environment?: string
  business?: string
}

export interface RiskIndicatorDto {
  indicatorId: number
  publicId: string
  name: string
  metricDefId: number
  assetScope: RiskAssetScope
  trendWindowS: number
  forecastHorizonS: number
  recoverThreshold: number
  unit: string
  samplingPeriodS: number
  enabled: boolean
  revision: number
}

export interface RiskIndicatorBody {
  name: string
  metricDefId: number
  assetScope: RiskAssetScope
  trendWindowS: number
  forecastHorizonS: number
  recoverThreshold: number
  unit: string
  samplingPeriodS: number
  enabled: boolean
}

export interface RiskIndicatorPatchBody {
  name?: string
  assetScope?: RiskAssetScope
  trendWindowS?: number
  forecastHorizonS?: number
  recoverThreshold?: number
  unit?: string
  samplingPeriodS?: number
  enabled?: boolean
  expectedRevision: number
}

export interface RiskForecastDto {
  forecastId: number
  publicId: string
  indicatorConfigId: number
  assetId: number
  forecastCreatedAt: string
  predictedTouchAt: string | null
  basis: {
    slope?: number
    intercept?: number
    r2?: number
    current_value?: number
    threshold?: number
    reason?: string
  }
  window: { trend_window_s?: number; horizon_s?: number; samples?: number }
  status: 'ACTIVE' | 'HIT' | 'MISSED' | 'EXPIRED'
  hitAt: string | null
  leadTimeS: number | null
  potentialImpact: Record<string, unknown>
}

export interface RiskRunResultDto {
  created: number
  skipped: { asset_id?: number; reason: string }[]
}

export interface RiskEvaluateResultDto {
  evaluated: number
  hit: number
  missed: number
  expired: number
}

/* ---------- SQL 模板（M2-AG-06 前端） ---------- */

export interface SqlTemplateDto {
  templateId: number
  publicId: string
  code: string
  datasourceId: number
  sqlText: string
  paramsSchemaJson: Record<string, unknown>
  maxRows: number
  timeoutS: number
  maskColumnsJson: string[]
  status: 'DRAFT' | 'ENABLED' | 'DISABLED'
  revision: number
}

export interface SqlTemplateBody {
  code: string
  datasourceId: number
  sqlText: string
  paramsSchemaJson?: Record<string, unknown>
  maxRows?: number
  timeoutS?: number
  maskColumnsJson?: string[]
  status?: 'DRAFT' | 'ENABLED' | 'DISABLED'
}

export interface SqlTemplatePatchBody {
  datasourceId?: number
  sqlText?: string
  paramsSchemaJson?: Record<string, unknown>
  maxRows?: number
  timeoutS?: number
  maskColumnsJson?: string[]
  status?: 'DRAFT' | 'ENABLED' | 'DISABLED'
  expectedRevision: number
}

/* ---------- 模型用量（GET /model-usage） ---------- */
export interface ModelUsageDayDto {
  day: string
  calls: number
  tokens: number
}

export interface ModelUsageDto {
  subjectType: 'USER' | 'APP'
  subjectRef: string
  start: string
  end: string
  calls: number
  promptTokens: number
  completionTokens: number
  totalTokens: number
  byDay: ModelUsageDayDto[]
}

