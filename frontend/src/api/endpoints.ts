/* 真实后端端点封装（VITE_USE_MOCK=false 时由 store 调用）
 * 端点：07-接口契约 §2.0 / §3.x；错误信封经 client.ts 抛 ApiClientError */
import { downloadFile, fetchOriginal, request, requestForm, serialize } from './client'
import { chatFilePreviewPath, resolveChatFileDownload, type ChatFileContext, type ChatFileItem } from '@/utils/chatFiles'
import type {
  AlertSourceBody,
  AlertSourceDto,
  AlertSourcePatchBody,
  AgentArtifactSignedUrlDto,
  AgentArtifactViewDto,
  AssistantConfigDto,
  AssistantConfigSaveBody,
  AssistantPublishResultDto,
  AssistantRollbackResultDto,
  CaseIngestResultDto,
  ChunkConfigDetailDto,
  ChunkConfigDto,
  ChunkOptionsDto,
  CleanPreviewDto,
  CleanResultDto,
  CleanStepDto,
  CleanStrategyDto,
  CleanStrategyOptionsDto,
  ConversationMessageDto,
  ConversationPolicySchemaDto,
  ConversationPolicyViewDto,
  ConversationSummaryDto,
  CredentialCreateBody,
  CredentialCreateResult,
  CredentialDto,
  DatasourceCreateBody,
  DatasourceDto,
  DatasourcePatchBody,
  DatasourceTestBody,
  DatasourceTestResult,
  EgressOption,
  FreeQueryPolicyDto,
  FreeQueryPolicySaveBody,
  IncidentListItem,
  IncidentListRowDto,
  IncidentMergeBody,
  IncidentRecordDto,
  IncidentSplitBody,
  JobDto,
  JobReconcileBody,
  KnowledgeDocumentRowDto,
  KnowledgeChunkDto,
  KnowledgeChunkGroupPageDto,
  KnowledgeChunkPageDto,
  KnowledgeSearchResultDto,
  VectorIndexStatusDto,
  KnowledgeSetDto,
  KnowledgeCategoryDto,
  KnowledgeSetMemberDto,
  KnowledgeSetPolicyFieldDto,
  PipelineDto,
  PipelineOptionsDto,
  PipelineRunDto,
  PipelineSaveBody,
  ModelUsageDto,
  ServiceAuthCatalogDto,
  ServiceAuthDetailDto,
  ServiceAuthSaveResultDto,
  ServiceAuthSubjectDto,
  PageResult,
  PreviewResultDto,
  ReleaseRowDto,
  ReportMetricDto,
  ReportResultDto,
  ReviewCaseDto,
  ReviewSubmitBody,
  GraphBuildDto,
  GraphRelationPreviewDto,
  GraphRelationSourceBody,
  GraphRelationSourceDto,
  DatasourceColumnsDto,
  DatasourceTablesDto,
  GraphConnectionCreateBody,
  GraphConnectionDto,
  GraphConnectionPatchBody,
  GraphConnectionProbeBody,
  GraphConnectionTestResult,
  GraphViewDto,
  RuleDraftSavedDto,
  RuleDslSchemaDto,
  RuleReplayDto,
  RuleVersionDetailDto,
  RuleVersionRowDto,
  RuleSetDto,
  RunDetails,
  RiskEvaluateResultDto,
  RiskForecastDto,
  RiskIndicatorBody,
  RiskIndicatorDto,
  RiskIndicatorPatchBody,
  RiskRunResultDto,
  SqlTemplateBody,
  SqlTemplateDto,
  SqlTemplatePatchBody,
  MetricDefinitionDto,
  SyncResultDto,
  TopologyPreviewDto,
  SyncStateDto,
  NotifyChannelBody,
  NotifyChannelDto,
  NotifyChannelPatchBody,
  ToolSetDto,
  UserPreferenceDto,
} from './types'

/* ---------- 事件 ---------- */
export function fetchIncidents(params: {
  status?: string
  business?: string
  page?: number
  pageSize?: number
}): Promise<PageResult<IncidentListItem>> {
  const q = new URLSearchParams()
  if (params.status) q.set('status', params.status)
  if (params.business) q.set('business', params.business)
  q.set('page', String(params.page ?? 1))
  q.set('page_size', String(params.pageSize ?? 20))
  return request<PageResult<IncidentListItem>>(`/api/v1/incidents?${q.toString()}`)
}

export function fetchIncident(id: string): Promise<IncidentRecordDto> {
  return request<IncidentRecordDto>(`/api/v1/incidents/${encodeURIComponent(id)}`)
}

/** 已复核案例（知识库「案例入库」下拉，避免手填 review_id） */
export function fetchReviewCases(params: {
  keyword?: string
  page?: number
  pageSize?: number
} = {}): Promise<PageResult<ReviewCaseDto>> {
  const q = new URLSearchParams()
  q.set('page', String(params.page ?? 1))
  q.set('page_size', String(params.pageSize ?? 50))
  if (params.keyword?.trim()) q.set('keyword', params.keyword.trim())
  return request<PageResult<ReviewCaseDto>>(`/api/v1/incidents/review-cases?${q.toString()}`)
}

export function submitReview(id: string, body: ReviewSubmitBody): Promise<void> {
  return request<void>(`/api/v1/incidents/${encodeURIComponent(id)}/reviews`, {
    method: 'POST',
    body,
  })
}

export function splitIncident(id: string, body: IncidentSplitBody): Promise<Record<string, unknown>> {
  return request(`/api/v1/incidents/${encodeURIComponent(id)}/split`, {
    method: 'POST',
    body,
  })
}

export function mergeIncident(id: string, body: IncidentMergeBody): Promise<Record<string, unknown>> {
  return request(`/api/v1/incidents/${encodeURIComponent(id)}/merge`, {
    method: 'POST',
    body,
  })
}

/** 列表行的真实形状（合并目标选择；后端未提供 severity/asset） */
export function fetchIncidentRows(page = 1, pageSize = 100): Promise<PageResult<IncidentListRowDto>> {
  return request<PageResult<IncidentListRowDto>>(
    `/api/v1/incidents?page=${page}&page_size=${pageSize}`,
  )
}

/* ---------- 上游接入来源（M4-56：数据源管理 · 上游接口） ---------- */
export function fetchAlertSources(): Promise<AlertSourceDto[]> {
  return request<AlertSourceDto[]>('/api/v1/alert-sources')
}

export function createAlertSource(body: AlertSourceBody): Promise<AlertSourceDto> {
  return request<AlertSourceDto>('/api/v1/alert-sources', { method: 'POST', body })
}

export function updateAlertSource(
  id: number, body: AlertSourcePatchBody,
): Promise<AlertSourceDto> {
  return request<AlertSourceDto>(`/api/v1/alert-sources/${id}`, { method: 'PATCH', body })
}

export function rotateAlertSourceToken(id: number): Promise<AlertSourceDto> {
  return request<AlertSourceDto>(`/api/v1/alert-sources/${id}/rotate-token`, { method: 'POST' })
}

export function deleteAlertSource(id: number): Promise<void> {
  return request<void>(`/api/v1/alert-sources/${id}`, { method: 'DELETE' })
}

/* ---------- 任务 ---------- */
export function fetchJobs(page = 1, deleted = false, pageSize = 10): Promise<PageResult<JobDto>> {
  const q = `page=${page}&page_size=${pageSize}${deleted ? '&deleted=true' : ''}`
  return request<PageResult<JobDto>>(`/api/v1/jobs?${q}`)
}


export async function deleteJob(jobId: number): Promise<void> {
  await request(`/api/v1/jobs/${encodeURIComponent(jobId)}`, { method: 'DELETE' })
}

/** 恢复软删除任务（M4-63）：POST /jobs/{id}/restore */
export async function restoreJob(jobId: number): Promise<void> {
  await request(`/api/v1/jobs/${encodeURIComponent(jobId)}/restore`, { method: 'POST' })
}

export async function deleteJobsBatch(jobIds: number[]): Promise<{ deleted: number[]; rejected: { job_id: number; reason: string }[] }> {
  return request('/api/v1/jobs/batch-delete', {
    method: 'POST',
    body: { job_ids: jobIds },
  })
}

export function fetchJob(id: string): Promise<JobDto> {
  return request<JobDto>(`/api/v1/jobs/${encodeURIComponent(id)}`)
}

export function retryJob(id: string): Promise<JobDto> {
  return request<JobDto>(`/api/v1/jobs/${encodeURIComponent(id)}/retry`, { method: 'POST' })
}

export function cancelJob(id: string): Promise<JobDto> {
  return request<JobDto>(`/api/v1/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST' })
}

export function reconcileJob(id: string, body: JobReconcileBody): Promise<JobDto> {
  return request<JobDto>(`/api/v1/jobs/${encodeURIComponent(id)}/reconcile`, {
    method: 'POST',
    body,
  })
}

/* ---------- M3-01 数据源 ---------- */
export function fetchDatasources(page = 1, pageSize = 20): Promise<PageResult<DatasourceDto>> {
  return request<PageResult<DatasourceDto>>(
    `/api/v1/datasources?page=${page}&page_size=${pageSize}`,
  )
}

/** 出站策略可选项：中文标签 + 当前实际放行的私网段（后端唯一来源） */
export function fetchEgressOptions(): Promise<EgressOption[]> {
  return request<EgressOption[]>(`/api/v1/datasources/egress-options`)
}

export function createDatasource(
  body: DatasourceCreateBody,
): Promise<{ datasourceId: number; publicId: string }> {
  return request(`/api/v1/datasources`, { method: 'POST', body })
}

export function updateDatasource(id: number, body: DatasourcePatchBody): Promise<DatasourceDto> {
  return request<DatasourceDto>(`/api/v1/datasources/${id}`, { method: 'PATCH', body })
}

export function deleteDatasource(id: number): Promise<void> {
  return request<void>(`/api/v1/datasources/${id}`, { method: 'DELETE' })
}

export function testDatasource(id: number): Promise<{ datasourceId: number; result: string }> {
  return request(`/api/v1/datasources/${id}/test_connection`, { method: 'POST' })
}

/** 存前试连：不落库，先验证再决定是否保存（MinIO/MySQL/金仓等同一入口） */
export function testDatasourceParams(
  body: DatasourceTestBody,
): Promise<DatasourceTestResult> {
  return request<DatasourceTestResult>(`/api/v1/datasources/test`, { method: 'POST', body })
}

/* ---------- 密钥库凭据 ---------- */
export function createCredential(
  body: CredentialCreateBody,
): Promise<CredentialCreateResult> {
  return request<CredentialCreateResult>(`/api/v1/credentials`, { method: 'POST', body })
}

/** 凭据元信息列表（不含密文），配置页下拉选择用 */
export function fetchCredentials(params: {
  keyword?: string
  ownerModule?: string
  page?: number
  pageSize?: number
} = {}): Promise<PageResult<CredentialDto>> {
  const q = new URLSearchParams()
  q.set('page', String(params.page ?? 1))
  q.set('page_size', String(params.pageSize ?? 100))
  if (params.keyword?.trim()) q.set('keyword', params.keyword.trim())
  if (params.ownerModule) q.set('owner_module', params.ownerModule)
  return request<PageResult<CredentialDto>>(`/api/v1/credentials?${q.toString()}`)
}

export function deleteCredential(id: number): Promise<{ deleted: number }> {
  return request<{ deleted: number }>(`/api/v1/credentials/${id}`, { method: 'DELETE' })
}

export function previewDatasource(id: number, rowPath?: string): Promise<PreviewResultDto> {
  return request<PreviewResultDto>(`/api/v1/datasources/${id}/preview`, {
    method: 'POST',
    body: rowPath ? { rowPath } : {},
  })
}

export function fetchSyncStates(id: number): Promise<SyncStateDto[]> {
  return request<SyncStateDto[]>(`/api/v1/datasources/${id}/sync-state`)
}

export function syncDatasource(id: number, streamKey?: string): Promise<SyncResultDto> {
  return request<SyncResultDto>(`/api/v1/datasources/${id}/sync`, {
    method: 'POST',
    body: streamKey ? { streamKey } : {},
  })
}

/* ---------- M3-02 规则工作台 ----------
 * raw: true → 保持规则 body 内 snake_case 键（event_type 等）不被响应映射改写。
 */
export function fetchRules(params: {
  page?: number
  pageSize?: number
  code?: string
  status?: string
}): Promise<PageResult<RuleVersionRowDto>> {
  const q = new URLSearchParams()
  q.set('page', String(params.page ?? 1))
  q.set('page_size', String(params.pageSize ?? 20))
  if (params.code) q.set('code', params.code)
  if (params.status) q.set('status', params.status)
  return request<PageResult<RuleVersionRowDto>>(`/api/v1/rules?${q.toString()}`, { raw: true })
}

/** 规则集列表（智能体配置页下拉） */
export function fetchRuleSets(): Promise<RuleSetDto[]> {
  return request<RuleSetDto[]>('/api/v1/rules/rule-sets', { raw: true })
}

export function fetchRuleVersion(id: number): Promise<RuleVersionDetailDto> {
  return request<RuleVersionDetailDto>(`/api/v1/rules/${id}`, { raw: true })
}

export function fetchRuleDslSchema(): Promise<RuleDslSchemaDto> {
  return request<RuleDslSchemaDto>('/api/v1/rules/dsl-schema', { raw: true })
}

export function saveRuleDraft(
  body: Record<string, unknown>,
  ruleDeps?: string[],
): Promise<RuleDraftSavedDto> {
  return request<RuleDraftSavedDto>(`/api/v1/rules/drafts`, {
    method: 'POST',
    body: ruleDeps ? { body, rule_deps: ruleDeps } : { body },
    raw: true,
  })
}

export function importRuleYaml(yaml: string): Promise<RuleDraftSavedDto> {
  return request<RuleDraftSavedDto>(`/api/v1/rules/import-yaml`, {
    method: 'POST',
    body: { yaml },
    raw: true,
  })
}

export function updateRuleDraft(
  id: number,
  body: Record<string, unknown>,
  expectedRevision?: number,
): Promise<{ rule_version_id: number; status: string; revision: number }> {
  return request(`/api/v1/rules/${id}/draft`, {
    method: 'PUT',
    body: expectedRevision == null ? { body } : { body, expected_revision: expectedRevision },
    raw: true,
  })
}

export function publishRule(
  id: number,
  expectedRevision: number,
): Promise<{ rule_version_id: number; status: string; version: number; published_at: string }> {
  return request(`/api/v1/rules/${id}/publish`, {
    method: 'POST',
    body: { expected_revision: expectedRevision },
    raw: true,
  })
}

export function setRuleEnabled(
  id: number,
  expectedRevision: number,
  enabled: boolean,
): Promise<{ rule_version_id: number; status: string }> {
  return request(`/api/v1/rules/${id}/${enabled ? 'enable' : 'disable'}`, {
    method: 'POST',
    body: { expected_revision: expectedRevision },
    raw: true,
  })
}

export function deleteRuleVersion(
  id: number,
  expectedRevision: number,
): Promise<{ rule_version_id: number; deleted: boolean; rule_set_deleted: boolean }> {
  return request(
    `/api/v1/rules/${id}?expected_revision=${encodeURIComponent(String(expectedRevision))}`,
    { method: 'DELETE', raw: true },
  )
}

export function replayRule(
  id: number,
  body: { start: string; end: string; asset_id?: number | null },
): Promise<RuleReplayDto> {
  return request<RuleReplayDto>(`/api/v1/rules/${id}/replays`, {
    method: 'POST',
    body,
    raw: true,
  })
}

/* ---------- M3-03 图谱构建（五 Tab + 七步发布） ---------- */
export function previewTopology(yaml: string): Promise<TopologyPreviewDto> {
  return request<TopologyPreviewDto>(`/api/v1/topology/preview`, {
    method: 'POST',
    body: { yaml },
  })
}

export function importTopology(yaml: string, publish = false): Promise<GraphBuildDto> {
  return request<GraphBuildDto>(`/api/v1/topology/import-yaml`, {
    method: 'POST',
    body: { yaml, publish },
  })
}

export function fetchGraphBuilds(
  page = 1,
  pageSize = 20,
  status?: string,
): Promise<PageResult<GraphBuildDto>> {
  const q = new URLSearchParams()
  q.set('page', String(page))
  q.set('page_size', String(pageSize))
  if (status) q.set('status', status)
  return request<PageResult<GraphBuildDto>>(`/api/v1/topology/builds?${q.toString()}`)
}

/* ---------- M4-21 关系接入（库表/接口 → 图谱边） ---------- */
export function fetchDatasourceTables(
  id: number,
  schema?: string,
  limit = 200,
): Promise<DatasourceTablesDto> {
  const q = new URLSearchParams()
  if (schema) q.set('schema', schema)
  q.set('limit', String(limit))
  return request<DatasourceTablesDto>(`/api/v1/datasources/${id}/tables?${q.toString()}`)
}

export function fetchDatasourceColumns(
  id: number,
  schema: string,
  table: string,
): Promise<DatasourceColumnsDto> {
  const q = new URLSearchParams({ schema, table })
  return request<DatasourceColumnsDto>(`/api/v1/datasources/${id}/columns?${q.toString()}`)
}

export function fetchRelationSources(): Promise<GraphRelationSourceDto[]> {
  return request<GraphRelationSourceDto[]>(`/api/v1/topology/relation-sources`)
}

export function createRelationSource(
  body: GraphRelationSourceBody,
): Promise<GraphRelationSourceDto> {
  return request<GraphRelationSourceDto>(`/api/v1/topology/relation-sources`, {
    method: 'POST',
    body,
  })
}

export function updateRelationSource(
  id: number,
  body: Partial<GraphRelationSourceBody> & { expectedRevision: number },
): Promise<GraphRelationSourceDto> {
  return request<GraphRelationSourceDto>(`/api/v1/topology/relation-sources/${id}`, {
    method: 'PATCH',
    body,
  })
}

export function deleteRelationSource(id: number): Promise<{ deleted: number }> {
  return request<{ deleted: number }>(`/api/v1/topology/relation-sources/${id}`, {
    method: 'DELETE',
  })
}

export function previewRelationDraft(body: {
  datasourceId: number
  configJson: Record<string, unknown>
  mappingJson: Record<string, unknown>
  name?: string
}): Promise<GraphRelationPreviewDto> {
  return request<GraphRelationPreviewDto>(
    `/api/v1/topology/relation-sources/preview-draft`,
    { method: 'POST', body },
  )
}

export function previewRelationSource(id: number): Promise<GraphRelationPreviewDto> {
  return request<GraphRelationPreviewDto>(
    `/api/v1/topology/relation-sources/${id}/preview`,
    { method: 'POST' },
  )
}

export function buildRelationSource(
  id: number,
  publish = false,
): Promise<GraphBuildDto & { relationSummary?: Record<string, unknown> }> {
  return request(`/api/v1/topology/relation-sources/${id}/build`, {
    method: 'POST',
    body: { publish },
  })
}

export function publishGraphBuild(id: number, expectedRevision: number): Promise<GraphBuildDto> {
  return request<GraphBuildDto>(`/api/v1/topology/builds/${id}/publish`, {
    method: 'POST',
    body: { expectedRevision },
  })
}

export function abortGraphBuild(id: number, expectedRevision: number): Promise<GraphBuildDto> {
  return request<GraphBuildDto>(`/api/v1/topology/builds/${id}/abort`, {
    method: 'POST',
    body: { expectedRevision },
  })
}

export function fetchGraphView(buildId?: number, limit = 500): Promise<GraphViewDto> {
  const q = new URLSearchParams()
  if (buildId != null) q.set('build_id', String(buildId))
  q.set('limit', String(limit))
  return request<GraphViewDto>(`/api/v1/topology/graph?${q.toString()}`)
}

/* ---------- M3-04 知识库 / 案例入库 ---------- */
export interface CleanConfigDto {
  strategy: string
  /** 策略库引用（strategy=STRATEGY 时生效） */
  strategyId?: number | null
  customRules?: { pattern: string; replacement?: string; isRegex?: boolean }[]
  excludePatterns?: string[]
}

export function uploadKnowledgeDocument(
  file: File,
  body: {
    title?: string
    ownerOrg?: string
    knowledgeSetIds?: number[]
    chunkConfig?: ChunkConfigDto
    cleanConfig?: CleanConfigDto
    /** 知识流水线模板 id；提供时走自动流水线（不暴露手动分段参数） */
    pipelineId?: number
  },
): Promise<{ docId: number; docPublicId: string; docVersionId: number; status: string; runId?: number; pipelineId?: number }> {
  const form = new FormData()
  form.append('file', file)
  if (body.title) form.append('title', body.title)
  if (body.ownerOrg) form.append('owner_org', body.ownerOrg)
  if (body.knowledgeSetIds?.length) {
    form.append('knowledge_set_ids', body.knowledgeSetIds.join(','))
  }
  if (body.pipelineId != null) form.append('pipeline_id', String(body.pipelineId))
  if (body.chunkConfig) form.append('chunk_config', JSON.stringify(serialize(body.chunkConfig)))
  if (body.cleanConfig) form.append('clean_config', JSON.stringify(serialize(body.cleanConfig)))
  return requestForm(`/api/v1/knowledge/documents`, form)
}

export function previewKnowledgeUpload(file: File, chunk: ChunkConfigDto, clean: CleanConfigDto) {
  const form = new FormData()
  form.append('file', file)
  form.append('chunk_config', JSON.stringify(serialize(chunk)))
  form.append('clean_config', JSON.stringify(serialize(clean)))
  return requestForm<{ total: number; warnings: string[]; chunks: {
    text: string; chars: number; section: string; child: boolean
  }[] }>('/api/v1/knowledge/documents/preview', form)
}

export function fetchChunkOptions(): Promise<ChunkOptionsDto> {
  return request<ChunkOptionsDto>(`/api/v1/knowledge/chunk-options`)
}

export function fetchDocumentChunkConfig(docVersionId: number): Promise<ChunkConfigDetailDto> {
  return request<ChunkConfigDetailDto>(
    `/api/v1/knowledge/documents/${docVersionId}/chunk-config`,
  )
}

export function fetchDocumentCleanResult(docVersionId: number): Promise<CleanResultDto> {
  return request<CleanResultDto>(
    `/api/v1/knowledge/documents/${docVersionId}/clean-result`,
  )
}

export interface DocumentCleanConfigDto {
  docVersionId: number
  status?: string | null
  cleanConfig?: {
    strategy?: string
    strategyId?: number | null
    strategyName?: string | null
    stepSummary?: string | null
    steps?: unknown[] | null
    customRules?: { pattern: string; replacement?: string; isRegex?: boolean }[]
    excludePatterns?: string[]
    llmFailurePolicy?: string | null
    [key: string]: unknown
  } | null
  stepSummary?: string | null
  /** v3 清洗策略绑定/回退审计（parse_meta_json.clean_config_binding） */
  cleanConfigBinding?: Record<string, unknown> | null
  clean_config_binding?: Record<string, unknown> | null
  warnings?: string[] | null
  [key: string]: unknown
}

export function fetchDocumentCleanConfig(docVersionId: number): Promise<DocumentCleanConfigDto> {
  return request<DocumentCleanConfigDto>(
    `/api/v1/knowledge/documents/${docVersionId}/clean-config`,
  )
}

export function updateDocumentChunkConfig(
  docVersionId: number,
  config: ChunkConfigDto,
): Promise<{ docVersionId: number; status: string; chunkConfig: ChunkConfigDto }> {
  return request(`/api/v1/knowledge/documents/${docVersionId}/chunk-config`, {
    method: 'PUT',
    body: config,
  })
}

/* ---------- 知识加工策略（M4-39）：清洗 / 语义分段策略库 ---------- */
export function fetchCleanStrategies(): Promise<CleanStrategyDto[]> {
  return request<CleanStrategyDto[]>(`/api/v1/knowledge/clean-strategies`)
}

export function fetchCleanStrategyOptions(): Promise<CleanStrategyOptionsDto> {
  return request<CleanStrategyOptionsDto>(`/api/v1/knowledge/clean-strategies/options`)
}

export function createCleanStrategy(body: {
  name: string
  description?: string | null
  steps: CleanStepDto[]
  llmFailurePolicy?: string
}): Promise<CleanStrategyDto> {
  return request<CleanStrategyDto>(`/api/v1/knowledge/clean-strategies`, {
    method: 'POST',
    body,
  })
}

export function updateCleanStrategy(
  id: number,
  body: {
    name?: string
    description?: string | null
    steps?: CleanStepDto[]
    llmFailurePolicy?: string
    status?: string
    expectedRevision?: number
  },
): Promise<CleanStrategyDto> {
  return request<CleanStrategyDto>(`/api/v1/knowledge/clean-strategies/${id}`, {
    method: 'PATCH',
    body,
  })
}

export function deleteCleanStrategy(id: number): Promise<{ deleted: boolean }> {
  return request(`/api/v1/knowledge/clean-strategies/${id}`, { method: 'DELETE' })
}

export function previewCleanStrategy(body: {
  text: string
  steps?: CleanStepDto[]
  strategyId?: number
  llmFailurePolicy?: string
}): Promise<CleanPreviewDto> {
  return request<CleanPreviewDto>(`/api/v1/knowledge/clean-strategies/preview`, {
    method: 'POST',
    body,
  })
}

/** 分段明细（树形）：父段分页，父段下挂对应子段 */
export function fetchDocumentChunkGroups(
  docVersionId: number,
  params: { page?: number; pageSize?: number; keyword?: string } = {},
): Promise<KnowledgeChunkGroupPageDto> {
  const q = new URLSearchParams()
  q.set('page', String(params.page ?? 1))
  q.set('page_size', String(params.pageSize ?? 10))
  q.set('grouped', 'true')
  if (params.keyword?.trim()) q.set('keyword', params.keyword.trim())
  return request<KnowledgeChunkGroupPageDto>(
    `/api/v1/knowledge/documents/${docVersionId}/chunks?${q.toString()}`,
  )
}

/** 人工修改分段正文：后端重新分词 + 向量化，立即生效 */
export function updateKnowledgeChunk(
  chunkId: number,
  content: string,
): Promise<KnowledgeChunkDto> {
  return request<KnowledgeChunkDto>(`/api/v1/knowledge/chunks/${chunkId}`, {
    method: 'PATCH',
    body: { content },
  })
}

export function fetchKnowledgeDocuments(params: {
  page?: number
  pageSize?: number
  status?: string
  knowledgeSetId?: number
}): Promise<PageResult<KnowledgeDocumentRowDto>> {
  const q = new URLSearchParams()
  q.set('page', String(params.page ?? 1))
  q.set('page_size', String(params.pageSize ?? 20))
  if (params.status) q.set('status', params.status)
  if (params.knowledgeSetId) q.set('knowledge_set_id', String(params.knowledgeSetId))
  return request<PageResult<KnowledgeDocumentRowDto>>(
    `/api/v1/knowledge/documents?${q.toString()}`,
  )
}

export function reprocessKnowledgeDocument(
  id: number,
  body?: { replan?: boolean },
): Promise<Record<string, unknown>> {
  return request(`/api/v1/knowledge/documents/${id}/reprocess`, {
    method: 'POST',
    ...(body && body.replan ? { body } : {}),
  })
}

/* ---------- 知识流水线：模板 / 选项 / 运行与决策 ---------- */
export function fetchKnowledgePipelines(): Promise<PipelineDto[]> {
  return request<PipelineDto[]>('/api/v1/knowledge/pipelines')
}

export function fetchKnowledgePipeline(id: number): Promise<PipelineDto> {
  return request<PipelineDto>(`/api/v1/knowledge/pipelines/${id}`)
}

export function createKnowledgePipeline(body: PipelineSaveBody): Promise<PipelineDto> {
  return request<PipelineDto>('/api/v1/knowledge/pipelines', { method: 'POST', body })
}

export function updateKnowledgePipeline(id: number, body: PipelineSaveBody): Promise<PipelineDto> {
  return request<PipelineDto>(`/api/v1/knowledge/pipelines/${id}`, { method: 'PUT', body })
}

export function fetchKnowledgePipelineOptions(): Promise<PipelineOptionsDto> {
  return request<PipelineOptionsDto>('/api/v1/knowledge/pipelines/options')
}

export function fetchKnowledgePipelineRuns(params: {
  documentId?: number
  docVersionId?: number
  pipelineId?: number
  status?: string
  page?: number
  pageSize?: number
} = {}): Promise<PipelineRunDto[] | PageResult<PipelineRunDto>> {
  const q = new URLSearchParams()
  if (params.documentId) q.set('document_id', String(params.documentId))
  if (params.docVersionId) q.set('doc_version_id', String(params.docVersionId))
  if (params.pipelineId) q.set('pipeline_id', String(params.pipelineId))
  if (params.status) q.set('status', params.status)
  if (params.page) q.set('page', String(params.page))
  if (params.pageSize) q.set('page_size', String(params.pageSize))
  const suffix = q.toString() ? `?${q.toString()}` : ''
  return request<PipelineRunDto[] | PageResult<PipelineRunDto>>(
    `/api/v1/knowledge/pipelines/runs${suffix}`,
  )
}

export function fetchKnowledgePipelineRun(runId: number): Promise<PipelineRunDto> {
  return request<PipelineRunDto>(`/api/v1/knowledge/pipelines/runs/${runId}`)
}

export function retryKnowledgePipelineRun(runId: number): Promise<Record<string, unknown>> {
  return request(`/api/v1/knowledge/pipelines/runs/${runId}/retry`, { method: 'POST' })
}

export function replanKnowledgePipelineRun(runId: number): Promise<Record<string, unknown>> {
  return request(`/api/v1/knowledge/pipelines/runs/${runId}/replan`, { method: 'POST' })
}

/** 向量索引诊断：集合是否存在、BM25 是否就绪、Milvus 行数与库内分段是否漂移。 */
export function fetchVectorIndexStatus(): Promise<VectorIndexStatusDto> {
  return request<VectorIndexStatusDto>('/api/v1/knowledge/vector-index/status')
}

/** 旧集合升级 BM25：删集合重建并重建该集合内全部版本（会短暂缺向量通道）。 */
export function upgradeVectorIndex(): Promise<Record<string, unknown>> {
  return request('/api/v1/knowledge/vector-index/upgrade', { method: 'POST' })
}

/** 重新上架已下架（DEPRECATED）文档：复用原版本重新解析/索引。 */
export function republishKnowledgeDocument(id: number): Promise<Record<string, unknown>> {
  return request(`/api/v1/knowledge/documents/${id}/republish`, { method: 'POST' })
}

/** 三通道检索（精确 / 关键词 / 向量 → RRF），返回 items 与 citations */
export function searchKnowledge(body: {
  keywordWeight?: number
  knowledgeSetIds: number[]
  query: string
  topK?: number
}): Promise<KnowledgeSearchResultDto> {
  return request<KnowledgeSearchResultDto>('/api/v1/knowledge/search', {
    method: 'POST',
    body: { knowledge_set_ids: body.knowledgeSetIds, query: body.query, keyword_weight: body.keywordWeight, top_k: body.topK ?? 8 },
    rawBody: true,
  })
}

/** 下载文档原件（attachment_id 即 doc_version_id） */
export function downloadKnowledgeAttachment(
  docVersionId: number,
  filename?: string,
): Promise<void> {
  return downloadFile(`/api/v1/knowledge/attachments/${docVersionId}`, filename ?? `attachment-${docVersionId}`)
}

export function deprecateKnowledgeDocument(
  id: number,
  reason = 'DELISTED',
): Promise<Record<string, unknown>> {
  return request(`/api/v1/knowledge/documents/${id}/deprecate`, {
    method: 'POST',
    body: { reason },
  })
}

export function fetchKnowledgeSets(params?: {
  includeDisabled?: boolean
  status?: string
  keyword?: string
}): Promise<KnowledgeSetDto[]> {
  const q = new URLSearchParams()
  if (params?.includeDisabled) q.set('include_disabled', 'true')
  if (params?.status) q.set('status', params.status)
  if (params?.keyword) q.set('keyword', params.keyword)
  const suffix = q.toString() ? `?${q.toString()}` : ''
  return request<KnowledgeSetDto[]>(`/api/v1/knowledge/sets${suffix}`)
}

export function fetchKnowledgeSetPolicyFields(): Promise<KnowledgeSetPolicyFieldDto[]> {
  return request<KnowledgeSetPolicyFieldDto[]>(`/api/v1/knowledge/sets/policy-fields`)
}

export function createKnowledgeSet(body: {
  name: string
  categoryId?: number | null
  retrieverConfig?: Record<string, unknown>
}): Promise<KnowledgeSetDto> {
  return request<KnowledgeSetDto>(`/api/v1/knowledge/sets`, { method: 'POST', body })
}

export function updateKnowledgeSet(
  id: number,
  body: {
    name?: string
    categoryId?: number | null
    retrieverConfig?: Record<string, unknown>
    status?: 'ACTIVE' | 'DISABLED'
    expectedRevision?: number
  },
): Promise<KnowledgeSetDto> {
  return request<KnowledgeSetDto>(`/api/v1/knowledge/sets/${id}`, {
    method: 'PATCH',
    body,
  })
}

/* ---------- 知识库分类字典（M4-64）：分类只能从字典里选 ---------- */
export function fetchKnowledgeCategories(includeDisabled = false): Promise<KnowledgeCategoryDto[]> {
  const suffix = includeDisabled ? '?include_disabled=true' : ''
  return request<KnowledgeCategoryDto[]>(`/api/v1/knowledge/categories${suffix}`)
}

export function createKnowledgeCategory(body: {
  name: string
  sortOrder?: number
}): Promise<KnowledgeCategoryDto> {
  return request<KnowledgeCategoryDto>(`/api/v1/knowledge/categories`, { method: 'POST', body })
}

export function updateKnowledgeCategory(
  id: number,
  body: { name?: string; sortOrder?: number; status?: 'ACTIVE' | 'DISABLED' },
): Promise<KnowledgeCategoryDto> {
  return request<KnowledgeCategoryDto>(`/api/v1/knowledge/categories/${id}`, {
    method: 'PATCH',
    body,
  })
}

export function deleteKnowledgeCategory(id: number): Promise<{ categoryId: number; deleted: boolean }> {
  return request(`/api/v1/knowledge/categories/${id}`, { method: 'DELETE' })
}

export function deleteKnowledgeSet(id: number): Promise<{ ksId: number; deleted: boolean }> {
  return request(`/api/v1/knowledge/sets/${id}`, { method: 'DELETE' })
}

export function fetchKnowledgeSetMembers(id: number): Promise<KnowledgeSetMemberDto[]> {
  return request<KnowledgeSetMemberDto[]>(`/api/v1/knowledge/sets/${id}/members`)
}

export function addKnowledgeSetMember(
  id: number,
  documentVersionId: number,
): Promise<{ memberId: number; ksId: number; documentVersionId: number; status: string }> {
  return request(`/api/v1/knowledge/sets/${id}/members`, {
    method: 'POST',
    body: { documentVersionId },
  })
}

export function removeKnowledgeSetMember(
  id: number,
  documentVersionId: number,
): Promise<{ memberId: number; status: string }> {
  return request(`/api/v1/knowledge/sets/${id}/members/${documentVersionId}`, {
    method: 'DELETE',
  })
}

/* ---------- 服务授权（用户/角色 × 知识集/工具集/智能体） ---------- */
export function fetchServiceAuthCatalog(includeAssets = true): Promise<ServiceAuthCatalogDto> {
  return request<ServiceAuthCatalogDto>(`/api/v1/service-authorizations/catalog?include_assets=${includeAssets}`)
}

export function fetchRoleAssets() {
  return request<{ assets: ServiceAuthCatalogDto['resources']['assets']; warning?: string }>(
    '/api/v1/service-authorizations/assets',
  )
}

export function fetchServiceAuthSubjects(
  subjectType?: 'USER' | 'ROLE',
): Promise<ServiceAuthSubjectDto[]> {
  const suffix = subjectType ? `?subject_type=${subjectType}` : ''
  return request<ServiceAuthSubjectDto[]>(`/api/v1/service-authorizations${suffix}`)
}

export function fetchServiceAuthDetail(
  subjectType: 'USER' | 'ROLE',
  subjectId: number,
): Promise<ServiceAuthDetailDto> {
  return request<ServiceAuthDetailDto>(
    `/api/v1/service-authorizations/${subjectType}/${subjectId}`,
  )
}

export function saveServiceAuth(
  subjectType: 'USER' | 'ROLE',
  subjectId: number,
  body: {
    knowledgeSetIds: number[] | '*'
    toolSetIds: number[] | '*'
    assistantIds: number[] | '*'
    datasourceIds?: number[] | '*'
    assetIds?: string[] | '*'
    codes?: string[]
    expectedRevision?: number
  },
): Promise<ServiceAuthSaveResultDto> {
  return request<ServiceAuthSaveResultDto>(
    `/api/v1/service-authorizations/${subjectType}/${subjectId}`,
    { method: 'PUT', body },
  )
}

export function ingestReviewCase(
  reviewId: number,
  knowledgeSetIds: number[],
): Promise<CaseIngestResultDto> {
  return request<CaseIngestResultDto>(`/api/v1/knowledge/cases/${reviewId}/ingest`, {
    method: 'POST',
    body: { knowledgeSetIds },
  })
}

/* ---------- M3-05 配置拆六类对象（raw/rawBody：字典键与契约字段不改写） ---------- */
export function fetchAssistantConfigs(): Promise<AssistantConfigDto[]> {
  return request<AssistantConfigDto[]>(`/api/v1/assistant/configs`, { raw: true })
}

export function saveAssistantConfig(
  body: AssistantConfigSaveBody,
): Promise<AssistantConfigDto> {
  return request<AssistantConfigDto>(`/api/v1/assistant/config`, {
    method: 'PUT',
    body,
    raw: true,
    rawBody: true,
  })
}

export function publishAssistantConfig(configId: number): Promise<AssistantPublishResultDto> {
  return request<AssistantPublishResultDto>(`/api/v1/assistant/publish`, {
    method: 'POST',
    body: { config_id: configId },
    raw: true,
    rawBody: true,
  })
}

/** 全局智能体自主查询策略（raw snake_case，统一 data 信封由 request 解包）。 */
export function fetchFreeQueryPolicy(): Promise<FreeQueryPolicyDto> {
  return request<FreeQueryPolicyDto>(`/api/v1/assistant/free-query-policy`, { raw: true })
}

export function saveFreeQueryPolicy(body: FreeQueryPolicySaveBody): Promise<FreeQueryPolicyDto> {
  return request<FreeQueryPolicyDto>(`/api/v1/assistant/free-query-policy`, {
    method: 'PUT',
    body,
    raw: true,
    rawBody: true,
  })
}

export function fetchAssistantActive(): Promise<Record<string, unknown> | null> {
  return request<Record<string, unknown> | null>(`/api/v1/assistant/active`, { raw: true })
}

export function fetchAssistantReleases(configId: number): Promise<ReleaseRowDto[]> {
  return request<ReleaseRowDto[]>(`/api/v1/assistant/configs/${configId}/releases`, {
    raw: true,
  })
}

export function rollbackAssistantConfig(
  configId: number,
  releaseId: number,
): Promise<AssistantRollbackResultDto> {
  return request<AssistantRollbackResultDto>(
    `/api/v1/assistant/configs/${configId}/rollback`,
    { method: 'POST', body: { release_id: releaseId }, raw: true, rawBody: true },
  )
}

export function deleteAssistantConfig(
  configId: number,
): Promise<{ configId: number; deleted: boolean }> {
  return request<{ configId: number; deleted: boolean }>(
    `/api/v1/assistant/configs/${configId}`,
    { method: 'DELETE' },
  )
}

/** 下架已发布智能体：status → DISABLED，保留发布指针（M4-77）。 */
export function disableAssistantConfig(configId: number): Promise<AssistantConfigDto> {
  return request<AssistantConfigDto>(
    `/api/v1/assistant/configs/${configId}/disable`,
    { method: 'POST', raw: true },
  )
}

/** 重新启用已下架智能体：沿用原发布版本。 */
export function enableAssistantConfig(configId: number): Promise<AssistantConfigDto> {
  return request<AssistantConfigDto>(
    `/api/v1/assistant/configs/${configId}/enable`,
    { method: 'POST', raw: true },
  )
}

export function fetchToolSets(): Promise<ToolSetDto[]> {
  return request<ToolSetDto[]>(`/api/v1/assistant/tool-sets`, { raw: true })
}

export function createToolSet(body: {
  name: string
  tools: string[]
}): Promise<ToolSetDto> {
  return request<ToolSetDto>(`/api/v1/assistant/tool-sets`, {
    method: 'POST',
    body,
    raw: true,
    rawBody: true,
  })
}

export function updateToolSet(
  toolSetId: number,
  body: {
    name?: string
    tools?: string[]
    status?: 'ACTIVE' | 'DISABLED'
    expected_revision?: number
  },
): Promise<ToolSetDto> {
  return request<ToolSetDto>(`/api/v1/assistant/tool-sets/${toolSetId}`, {
    method: 'PUT',
    body,
    raw: true,
    rawBody: true,
  })
}

/* ---------- M3-09 报表（raw snake_case 契约：口径 formula / 结果 rows 保持原样） ---------- */
export function fetchReportMetrics(): Promise<ReportMetricDto[]> {
  return request<ReportMetricDto[]>('/api/v1/reports/metrics', { raw: true })
}

export interface ReportQuery {
  start: string
  end: string
  business?: string
  environment?: string
}

function reportQuery(params: ReportQuery): string {
  const q = new URLSearchParams()
  q.set('start', params.start)
  q.set('end', params.end)
  if (params.business) q.set('business', params.business)
  if (params.environment) q.set('environment', params.environment)
  return q.toString()
}

export function fetchReport(code: string, params: ReportQuery): Promise<ReportResultDto> {
  return request<ReportResultDto>(`/api/v1/reports/${encodeURIComponent(code)}?${reportQuery(params)}`, {
    raw: true,
  })
}

export function fetchReportsAll(params: ReportQuery): Promise<ReportResultDto[]> {
  return request<ReportResultDto[]>(`/api/v1/reports?${reportQuery(params)}`, { raw: true })
}

/* ---------- M4 系统配置：探针 / 容器 / 模型 / 会话 / 开放接口 ---------- */
export type AdminRow = Record<string, unknown>

/** 权限目录项（GET /api/v1/permissions）：中文模块 + 说明，供角色页分组勾选 */
export interface PermissionDto {
  code: string
  name: string
  description: string
  group: string
  groupOrder: number
  stage: string
  kind: 'PLATFORM' | 'TOOL'
}

export function fetchProbes(page = 1, pageSize = 50): Promise<PageResult<AdminRow>> {
  return request(`/api/v1/probes?page=${page}&page_size=${pageSize}`)
}

export function createProbe(body: {
  name: string
  hostIp?: string | null
  arch?: string | null
  reportPeriodS?: number
  heartbeatPeriodS?: number
  tokenTtlS?: number | null
  installDir?: string | null
  collectDir?: string | null
  collectItems?: Record<string, unknown> | null
}): Promise<AdminRow> {
  return request('/api/v1/probes', { method: 'POST', body })
}

/** 修改采集/心跳周期：下一次心跳下发，探针热更新（无需重装） */
export function updateProbeConfig(
  id: number,
  body: { reportPeriodS?: number; heartbeatPeriodS?: number },
): Promise<AdminRow> {
  return request(`/api/v1/probes/${id}`, { method: 'PATCH', body })
}

/** 吊销探针；默认同时按已保存/本次提供的 SSH 凭据卸载服务器上的程序 */
export function revokeProbe(
  id: number,
  body?: {
    uninstall?: boolean
    port?: number
    username?: string
    password?: string
    privateKey?: string
    passphrase?: string
    sudoPassword?: string
    allowUnknownHostKey?: boolean
  },
): Promise<AdminRow> {
  return request(`/api/v1/probes/${id}/revoke`, {
    method: 'POST',
    body: body ?? { uninstall: false },
  })
}

/** 一键重装（SSH）：复用探针记录 → 安装当前包 → 注册 → 重启 → 采集自检 */
export function reinstallProbe(
  id: number,
  body: {
    platformBaseUrl: string
    host?: string
    port?: number
    username?: string
    password?: string
    privateKey?: string
    passphrase?: string
    sudoPassword?: string
    allowUnknownHostKey?: boolean
    saveCredential?: boolean
    selftest?: boolean
    arch?: string
    environment?: string
  },
): Promise<AdminRow> {
  return request(`/api/v1/probes/${id}/reinstall`, { method: 'POST', body })
}

/** 探针详情：登记信息 + 最近心跳快照 + 凭证摘要 + 上报统计 */
export function fetchProbeDetail(id: number): Promise<AdminRow> {
  return request(`/api/v1/probes/${id}`)
}

/** 上报/补传明细（新记录在前）；kind 可选 METRIC/ALERT/RECOVERY/HEARTBEAT */
export function fetchProbeReports(
  id: number,
  params: { kind?: string; page?: number; pageSize?: number } = {},
): Promise<PageResult<AdminRow>> {
  const q = new URLSearchParams({
    page: String(params.page ?? 1),
    page_size: String(params.pageSize ?? 20),
  })
  if (params.kind) q.set('kind', params.kind)
  return request(`/api/v1/probes/${id}/reports?${q.toString()}`)
}

/** 删除探针（仅已吊销/凭据过期；后端返回被清理的凭证、上报与升级行数） */
export function deleteProbe(id: number): Promise<AdminRow> {
  return request(`/api/v1/probes/${id}`, { method: 'DELETE' })
}

export function refreshProbeToken(id: number, tokenTtlS?: number | null): Promise<AdminRow> {
  return request(`/api/v1/probes/${id}/register-token`, {
    method: 'POST',
    body: tokenTtlS ? { tokenTtlS } : {},
  })
}

export function upgradeProbe(id: number, body: {
  toVersion: string
  action?: string
  approvalId?: number | null
  artifactUrl?: string | null
  sha256?: string | null
}): Promise<AdminRow> {
  return request(`/api/v1/probes/${id}/upgrade`, { method: 'POST', body })
}

/** 批量登记探针（A 路：平台只签发令牌与命令，安装由运维执行） */
export function batchInstallProbes(items: Array<{
  name: string
  hostIp?: string | null
  arch?: string | null
  reportPeriodS?: number
  heartbeatPeriodS?: number
  tokenTtlS?: number | null
}>): Promise<AdminRow> {
  return request('/api/v1/probes/batch-install', { method: 'POST', body: { items } })
}

/** 下载单机部署包（B/C 路复用：二进制 + 安装脚本 + 已填平台地址的 probe.yaml） */
export function downloadProbeBundle(params: {
  arch: string
  platformBaseUrl: string
  environment?: string
}): Promise<void> {
  const q = new URLSearchParams({
    arch: params.arch,
    platform_base_url: params.platformBaseUrl,
    environment: params.environment || 'prod',
  })
  return downloadFile(
    `/api/v1/probes/bundle?${q.toString()}`,
    `ywprobe-bundle-${params.arch}.tar.gz`,
  )
}

export interface ProbeAnsibleTemplates {
  arch: string
  bundleFilename: string
  playbookFilename: string
  inventoryFilename: string
  playbook: string
  inventory: string
}

/** Ansible 批量安装模板（B 路：跳板机执行） */
export function fetchProbeAnsible(arch = 'x86_64'): Promise<ProbeAnsibleTemplates> {
  return request<ProbeAnsibleTemplates>(`/api/v1/probes/ansible?arch=${encodeURIComponent(arch)}`)
}

export interface ProbeSshHost {
  name: string
  host: string
  port?: number
  username?: string
  credentialId?: number | null
  password?: string | null
  privateKey?: string | null
  passphrase?: string | null
  sudoPassword?: string | null
  reportPeriodS?: number
  /** 加密保存 SSH 凭据，吊销时可自动卸载、重装时复用 */
  saveCredential?: boolean
}

export interface ProbeSshInstallBody {
  hosts: ProbeSshHost[]
  arch: string
  platformBaseUrl: string
  environment?: string
  allowUnknownHostKey?: boolean
  overwriteConfig?: boolean
  timeoutS?: number
}

/** SSH 直装（C 路：管理员显式触发；凭据不落库） */
export function sshInstallProbes(body: ProbeSshInstallBody): Promise<AdminRow> {
  return request('/api/v1/probes/ssh-install', { method: 'POST', body })
}

export function fetchContainerProjects(): Promise<AdminRow[]> { return request('/api/v1/container-projects') }
export function createContainerProject(body: { code: string; name: string; registryUrl: string; assetId?: number | null; credentialId?: number | null }): Promise<AdminRow> {
  return request('/api/v1/container-projects', { method: 'POST', body })
}
export function fetchDeployEnvironments(): Promise<AdminRow[]> { return request('/api/v1/deploy-environments') }
export function createDeployEnvironment(body: { code: string; name: string; executorIdentity: string; constraints?: Record<string, unknown> }): Promise<AdminRow> {
  return request('/api/v1/deploy-environments', { method: 'POST', body })
}
export function fetchDeployTemplates(): Promise<AdminRow[]> { return request('/api/v1/deploy-templates') }
export function createDeployTemplate(body: { code: string; content: Record<string, unknown>; version?: number | null }): Promise<AdminRow> {
  return request('/api/v1/deploy-templates', { method: 'POST', body })
}
export function fetchDeployments(params: { status?: string; projectId?: number; environmentId?: number; limit?: number } = {}): Promise<AdminRow[]> {
  const q = new URLSearchParams()
  if (params.status) q.set('status', params.status)
  if (params.projectId) q.set('project_id', String(params.projectId))
  if (params.environmentId) q.set('environment_id', String(params.environmentId))
  q.set('limit', String(params.limit ?? 100))
  return request(`/api/v1/deployments?${q.toString()}`)
}
export function createDeployment(body: { projectId: number; versionId: number; environmentId: number; templateId: number }): Promise<AdminRow> {
  return request('/api/v1/deployments', { method: 'POST', body })
}
export function addContainerVersion(projectId: number, body: { versionTag: string; imageDigest: string; buildMeta?: Record<string, unknown> }): Promise<AdminRow> {
  return request(`/api/v1/container-projects/${projectId}/versions`, { method: 'POST', body })
}
export function startDeployment(id: number, checkpoint: Record<string, unknown> = {}): Promise<AdminRow> {
  return request(`/api/v1/deployments/${id}/start`, { method: 'POST', body: { checkpoint } })
}
export function requestDeploymentCancel(id: number): Promise<AdminRow> {
  return request(`/api/v1/deployments/${id}/cancel-request`, { method: 'POST' })
}
export function rollbackDeployment(id: number, reason?: string | null): Promise<AdminRow> {
  return request(`/api/v1/deployments/${id}/rollback`, { method: 'POST', body: { reason: reason ?? null } })
}

export function fetchModelQuotas(): Promise<AdminRow[]> { return request('/api/v1/model-quotas') }

/** GET /model-usage：按主体与时间窗汇总调用次数与 token */
export function fetchModelUsage(params: {
  subjectType: 'USER' | 'APP'
  subjectRef: string
  start: string
  end: string
}): Promise<ModelUsageDto> {
  const q = new URLSearchParams({
    subject_type: params.subjectType,
    subject_ref: params.subjectRef,
    start: params.start,
    end: params.end,
  })
  return request<ModelUsageDto>(`/api/v1/model-usage?${q.toString()}`)
}
export function createModelQuota(body: { subjectType: 'USER' | 'APP'; subjectRef: string; maxConcurrency: number; dailyTokenLimit?: number | null; qpsLimit?: number | null; alertThresholdPct: number; enabled: boolean }): Promise<AdminRow> {
  return request('/api/v1/model-quotas', { method: 'POST', body })
}
export function fetchModelRoutes(capability?: string): Promise<AdminRow[]> {
  return request(`/api/v1/model-routes${capability ? `?capability=${encodeURIComponent(capability)}` : ''}`)
}
export function fetchModelConfigs(capability?: string): Promise<AdminRow[]> {
  return request(`/api/v1/model-configs${capability ? `?capability=${encodeURIComponent(capability)}` : ''}`)
}
export function updateModelRoute(id: number, body: { fallbackConfigId?: number | null; quotaRef?: string | null; priority?: number | null; enabled?: boolean | null }): Promise<AdminRow> {
  return request(`/api/v1/model-routes/${id}`, { method: 'PATCH', body })
}
export type ModelCapability = 'CHAT' | 'EMBEDDING' | 'RERANK' | 'OCR' | 'OTHER'

/** 能力字段规格（M4-43）：后端唯一契约，前端据此渲染专属表单 */
export interface ModelCapabilityField {
  key: string
  label: string
  type: 'int' | 'float' | 'bool' | 'enum' | 'string'
  min?: number
  max?: number
  max_length?: number
  placeholder?: string
  help?: string
  default?: unknown
  options?: { value: string; label: string }[]
}

export interface ModelCapabilitySpec {
  capability: ModelCapability
  label: string
  glyph: string
  tagline: string
  columns: string[]
  params: ModelCapabilityField[]
  hint: string
}

export function fetchModelCapabilitySpecs(): Promise<ModelCapabilitySpec[]> {
  return request('/api/v1/model-capability-specs')
}
export function createModelRoute(body: {
  capability: ModelCapability
  configId: number
  routeKey?: string | null
  priority?: number
  fallbackConfigId?: number | null
  quotaRef?: string | null
  enabled?: boolean
}): Promise<AdminRow> {
  return request('/api/v1/model-routes', { method: 'POST', body })
}
export function deleteModelRoute(id: number): Promise<AdminRow> {
  return request(`/api/v1/model-routes/${id}`, { method: 'DELETE' })
}

/* ---------- M4-19 模型接入：供应商 / 模型配置 ---------- */
export function fetchModelProviders(): Promise<AdminRow[]> { return request('/api/v1/model-providers') }
export function createModelProvider(body: {
  name: string
  baseUrl: string
  apiKey?: string | null
  enabled?: boolean
}): Promise<AdminRow> {
  return request('/api/v1/model-providers', { method: 'POST', body })
}
export function updateModelProvider(id: number, body: {
  name?: string
  baseUrl?: string
  apiKey?: string | null
  clearApiKey?: boolean
  enabled?: boolean
}): Promise<AdminRow> {
  return request(`/api/v1/model-providers/${id}`, { method: 'PATCH', body })
}
export function deleteModelProvider(id: number): Promise<AdminRow> {
  return request(`/api/v1/model-providers/${id}`, { method: 'DELETE' })
}
/** 测试已保存供应商（GET {base_url}/models，不发送业务数据） */
export function testModelProvider(id: number): Promise<AdminRow> {
  return request(`/api/v1/model-providers/${id}/test`, { method: 'POST' })
}
/** 存前试连：只校验地址与凭据可达，不落库 */
export function testModelProviderParams(body: {
  baseUrl: string
  apiKey?: string | null
}): Promise<AdminRow> {
  return request('/api/v1/model-providers/test', { method: 'POST', body })
}
/** 读取供应商 /models 的可用模型清单（只读探测，不落库） */
export interface ProviderModelDto {
  id: string
  ownedBy: string
  capability: ModelCapability | 'UNKNOWN' | 'OTHER'
  capabilityInferred: boolean
  alreadyAdded: boolean
}

export interface ProviderModelsDto {
  providerId: number
  providerName: string
  baseUrl: string
  ok: boolean
  detail: string
  latencyMs: number
  capability: ModelCapability | null
  total: number
  count: number
  unknownCount: number
  models: ProviderModelDto[]
}

export function fetchProviderModels(
  id: number, capability?: ModelCapability,
): Promise<ProviderModelsDto> {
  const qs = capability ? `?capability=${capability}` : ''
  return request(`/api/v1/model-providers/${id}/models${qs}`)
}

export interface ModelConfigTestDto {
  providerId: number
  providerName: string
  capability: ModelCapability
  modelName: string
  ok: boolean
  detail: string
  latencyMs: number
}

/** 存前试连单个模型：按能力发一次最小真实调用，不落库、不计用量、不触发熔断 */
export function testModelConfigParams(body: {
  providerId: number
  capability: ModelCapability
  modelName: string
  maxTokens?: number | null
  temperature?: number | null
  params?: Record<string, unknown> | null
}): Promise<ModelConfigTestDto> {
  return request('/api/v1/model-configs/test', { method: 'POST', body })
}

export function createModelConfig(body: {
  providerId: number
  capability: ModelCapability
  modelName: string
  maxTokens?: number | null
  temperature?: number | null
  params?: Record<string, unknown> | null
  enabled?: boolean
  makeDefaultRoute?: boolean
  routeKey?: string | null
  priority?: number
}): Promise<AdminRow> {
  return request('/api/v1/model-configs', { method: 'POST', body })
}
export function updateModelConfig(id: number, body: {
  providerId?: number
  capability?: ModelCapability
  modelName?: string
  maxTokens?: number | null
  temperature?: number | null
  params?: Record<string, unknown> | null
  enabled?: boolean
}): Promise<AdminRow> {
  return request(`/api/v1/model-configs/${id}`, { method: 'PATCH', body })
}
export function deleteModelConfig(id: number): Promise<AdminRow> {
  return request(`/api/v1/model-configs/${id}`, { method: 'DELETE' })
}

export function updateModelQuota(id: number, body: { maxConcurrency?: number; dailyTokenLimit?: number | null; qpsLimit?: number | null; alertThresholdPct?: number; enabled?: boolean; expectedRevision: number }): Promise<AdminRow> {
  return request(`/api/v1/model-quotas/${id}`, { method: 'PATCH', body })
}

export function fetchConversations(page = 1, pageSize = 30): Promise<PageResult<ConversationSummaryDto>> {
  return request<PageResult<ConversationSummaryDto>>(`/api/v1/conversations?page=${page}&page_size=${pageSize}`)
}
export function fetchConversationMessages(id: string, limit = 100): Promise<ConversationMessageDto[]> {
  return request<Array<ConversationMessageDto & { message_id?: string; created_at?: string }>>(
    `/api/v1/conversations/${encodeURIComponent(id)}/messages?limit=${limit}`, { raw: true },
  ).then(rows => rows.map(({ message_id, created_at, ...row }) => ({
    ...row, messageId: message_id, createdAt: created_at,
  })))
}

/** 下载用户消息的原始附件（鉴权端点，带 Bearer）。 */
export function downloadConversationAttachment(conversationId: string, messageId: string, index: number, filename = 'attachment'): Promise<void> {
  return downloadFile(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/attachments/${index}`,
    filename,
  )
}

/** 读取生成产物元数据（鉴权，仅本人产物可读）。 */
export function fetchAgentArtifact(artifactId: string): Promise<AgentArtifactViewDto> {
  return request<AgentArtifactViewDto>(`/api/v1/agent-artifacts/${encodeURIComponent(artifactId)}`)
}

/** 申请短时 MinIO 临时下载链接（鉴权，默认 300s，后端限制 30-3600s）。 */
export function fetchAgentArtifactSignedUrl(artifactId: string, expiresS?: number): Promise<AgentArtifactSignedUrlDto> {
  return request<AgentArtifactSignedUrlDto>(
    `/api/v1/agent-artifacts/${encodeURIComponent(artifactId)}/signed-url`,
    { method: 'POST', body: expiresS != null ? { expiresS } : {} },
  )
}

function openSignedDownload(url: string, filename: string) {
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.rel = 'noopener'
  link.target = '_blank'
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  link.remove()
}

/**
 * 下载对话文件卡片：
 * - 已有临时签名链接：直接触发浏览器下载；
 * - 鉴权端点（如 /api/v1/agent-artifacts/{id}/download）：带 Bearer 拉取 blob；
 * - 签名链接过期但仍有 artifact_id：重新 POST signed-url 取新链接后下载；
 * - 生成中/失败/无下载信息：抛出可读中文错误。
 */
export async function downloadChatFile(file: ChatFileItem, ctx: ChatFileContext = {}): Promise<void> {
  const plan = resolveChatFileDownload(file, ctx)
  if (plan.mode === 'auth') {
    await downloadFile(plan.url, plan.filename)
    return
  }
  if (plan.mode === 'signed') {
    openSignedDownload(plan.url, plan.filename)
    return
  }
  const artifactId = file.fileId
  if (plan.expired && artifactId && file.status === 'ready') {
    const signed = await fetchAgentArtifactSignedUrl(artifactId)
    if (signed?.url) {
      openSignedDownload(signed.url, signed.filename || plan.filename)
      return
    }
  }
  throw new Error(plan.reason || '该文件暂不支持下载')
}

/**
 * Item72：鉴权拉取生成文件内容用于工作区预览。
 * 只请求 /api/v1/agent-artifacts/{id}/download（Bearer），不打开/暴露对象存储签名 URL。
 */
export async function previewChatFile(file: ChatFileItem, signal?: AbortSignal): Promise<File> {
  const path = chatFilePreviewPath(file)
  if (!path) throw new Error('该文件暂不支持在线预览，请下载原件查看。')
  const res = await fetchOriginal(path, signal)
  const blob = await res.blob()
  if (!blob.size) throw new Error('文件内容为空，无法预览。')
  const type = file.mimeType || (blob.type && blob.type !== 'application/octet-stream' ? blob.type : '')
  return new File([blob], file.name || '未命名文件', { type })
}

/* ---- 历史会话留存（管理中心 · audit:read，跨用户只读） ---- */
export interface AuditConversationQuery {
  page?: number
  pageSize?: number
  userId?: number
  keyword?: string
}

export function fetchAuditConversations(query: AuditConversationQuery = {}): Promise<PageResult<AdminRow>> {
  const q = new URLSearchParams()
  q.set('page', String(query.page ?? 1))
  q.set('page_size', String(query.pageSize ?? 20))
  if (query.userId) q.set('user_id', String(query.userId))
  if (query.keyword?.trim()) q.set('keyword', query.keyword.trim())
  return request<PageResult<AdminRow>>(`/api/v1/audit/conversations?${q.toString()}`)
}

export interface AuditConversationDetail {
  conversation: AdminRow
  policy: ConversationPolicyViewDto
}

export function fetchAuditConversation(id: string): Promise<AuditConversationDetail> {
  return request<AuditConversationDetail>(
    `/api/v1/audit/conversations/${encodeURIComponent(id)}`, { raw: true })
}

export function fetchAuditConversationMessages(id: string, limit = 100): Promise<AdminRow[]> {
  return request<AdminRow[]>(
    `/api/v1/audit/conversations/${encodeURIComponent(id)}/messages?limit=${limit}`,
    { raw: true })
}

/* ---- M2 对话运行（SSE 之外的普通请求） ---- */
export function fetchRunDetails(id: string): Promise<RunDetails> {
  return request<RunDetails>(`/api/v1/runs/${encodeURIComponent(id)}`, { raw: true })
}

export function cancelRun(id: string): Promise<{ runId?: string; status?: string; cancelRequested?: boolean; cancelReason?: string | null }> {
  return request(`/api/v1/runs/${encodeURIComponent(id)}/cancel`, { method: 'POST', envelope: false })
}

export function selectCandidateSet(id: string, index: number): Promise<{ duplicate?: boolean; runId?: string | null; candidateSetId?: string }> {
  return request(`/api/v1/candidate-sets/${encodeURIComponent(id)}/select`, {
    method: 'POST',
    body: { index },
    envelope: false,
  })
}

/* ---- M4-13 对话策略 ---- */
export function fetchConversationPolicySchema(): Promise<ConversationPolicySchemaDto> {
  return request<ConversationPolicySchemaDto>(`/api/v1/assistant/conversation-policy/schema`, {
    raw: true,
  })
}

/* ---- M4-17 长期偏好 ---- */
export function fetchPreferences(): Promise<UserPreferenceDto[]> {
  return request<UserPreferenceDto[]>('/api/v1/preferences', { raw: true })
}

export function savePreference(
  key: string,
  body: { value: Record<string, unknown>; expected_revision?: number | null },
): Promise<UserPreferenceDto> {
  return request<UserPreferenceDto>(`/api/v1/preferences/${encodeURIComponent(key)}`, {
    method: 'PUT',
    body,
    raw: true,
    rawBody: true,
  })
}

export function deletePreference(
  key: string,
  expectedRevision?: number,
): Promise<{ key: string; deleted: boolean }> {
  const query =
    expectedRevision == null ? '' : `?expected_revision=${encodeURIComponent(String(expectedRevision))}`
  return request<{ key: string; deleted: boolean }>(
    `/api/v1/preferences/${encodeURIComponent(key)}${query}`,
    { method: 'DELETE', raw: true },
  )
}

export function fetchApiKeys(): Promise<AdminRow[]> { return request('/api/v1/api-keys') }
export function createApiKey(body: { name: string; scopes: string[]; ownerUserId?: number | null; ownerApp?: string | null; assistantRef?: string | null; expiresAt?: string | null }): Promise<AdminRow> {
  return request('/api/v1/api-keys', { method: 'POST', body })
}
export function revokeApiKey(id: number): Promise<AdminRow> { return request(`/api/v1/api-keys/${id}`, { method: 'DELETE' }) }
export function fetchApiKeyUsage(id: number, days = 7): Promise<AdminRow> {
  return request(`/api/v1/api-keys/${id}/usage?days=${days}`)
}
export function fetchEmbedTokens(assistantRef?: string): Promise<AdminRow[]> {
  return request(`/api/v1/embed/tokens${assistantRef ? `?assistant_ref=${encodeURIComponent(assistantRef)}` : ''}`)
}
export function createEmbedToken(body: { assistantRef: string; origins: string[]; scopes?: string[] | null; ttlS: number }): Promise<AdminRow> {
  return request('/api/v1/embed/tokens', { method: 'POST', body })
}
export function revokeEmbedToken(id: number): Promise<AdminRow> { return request(`/api/v1/embed/tokens/${id}`, { method: 'DELETE' }) }

/* ---------- 系统配置：用户 / 组织 / 角色 / 权限 / 审计 ---------- */
export function fetchUsers(params: { keyword?: string; status?: string; orgId?: number; page?: number; pageSize?: number } = {}): Promise<PageResult<AdminRow>> {
  const q = new URLSearchParams()
  q.set('page', String(params.page ?? 1))
  q.set('page_size', String(params.pageSize ?? 20))
  if (params.keyword) q.set('keyword', params.keyword)
  if (params.status) q.set('status', params.status)
  if (params.orgId) q.set('org_id', String(params.orgId))
  return request(`/api/v1/users?${q.toString()}`)
}
export function createUser(body: { username: string; password: string; displayName?: string; orgId?: number | null; roleIds?: number[]; status?: string }): Promise<{ userId: number }> {
  return request('/api/v1/users', { method: 'POST', body })
}
export function updateUser(id: number, body: { displayName?: string; orgId?: number | null; status?: string; password?: string; changeOrg?: boolean }): Promise<{ userId: number }> {
  return request(`/api/v1/users/${id}`, { method: 'PATCH', body })
}
export function deleteUser(id: number): Promise<{ userId: number }> {
  return request(`/api/v1/users/${id}`, { method: 'DELETE' })
}
export function setUserRoles(id: number, roleIds: number[]): Promise<AdminRow> {
  return request(`/api/v1/users/${id}/roles`, { method: 'PUT', body: { roleIds } })
}

export function fetchOrgs(): Promise<AdminRow[]> { return request('/api/v1/orgs') }
export function createOrg(body: { code: string; name: string; parentId?: number | null }): Promise<{ orgId: number }> {
  return request('/api/v1/orgs', { method: 'POST', body })
}
export function updateOrg(id: number, body: { name?: string; status?: string }): Promise<AdminRow> {
  return request(`/api/v1/orgs/${id}`, { method: 'PATCH', body })
}
export function deleteOrg(id: number): Promise<AdminRow> { return request(`/api/v1/orgs/${id}`, { method: 'DELETE' }) }

export function fetchRoles(): Promise<AdminRow[]> { return request('/api/v1/roles') }
export function createRole(body: { code: string; name: string; description?: string | null }): Promise<{ roleId: number }> {
  return request('/api/v1/roles', { method: 'POST', body })
}
export function updateRole(id: number, body: { name?: string; description?: string | null; status?: string; expectedRevision?: number }): Promise<AdminRow> {
  return request(`/api/v1/roles/${id}`, { method: 'PATCH', body })
}
export function deleteRole(id: number): Promise<AdminRow> { return request(`/api/v1/roles/${id}`, { method: 'DELETE' }) }
export function fetchRolePermissions(id: number): Promise<string[]> { return request(`/api/v1/roles/${id}/permissions`) }
export function setRolePermissions(id: number, codes: string[]): Promise<AdminRow> {
  return request(`/api/v1/roles/${id}/permissions`, { method: 'PUT', body: { codes } })
}
export function fetchPermissions(): Promise<PermissionDto[]> { return request('/api/v1/permissions') }

export function fetchAuditLogs(params: {
  eventCode?: string; objectType?: string; objectId?: string; subjectId?: string
  createdBy?: string; result?: string; from?: string; to?: string
  page?: number; pageSize?: number
} = {}): Promise<PageResult<AdminRow>> {
  const q = new URLSearchParams()
  q.set('page', String(params.page ?? 1))
  q.set('page_size', String(params.pageSize ?? 20))
  if (params.eventCode) q.set('event_code', params.eventCode)
  if (params.objectType) q.set('object_type', params.objectType)
  if (params.objectId) q.set('object_id', params.objectId)
  if (params.subjectId) q.set('subject_id', params.subjectId)
  if (params.createdBy) q.set('created_by', params.createdBy)
  if (params.result) q.set('result', params.result)
  if (params.from) q.set('from', params.from)
  if (params.to) q.set('to', params.to)
  return request(`/api/v1/audit-logs?${q.toString()}`)
}
export function fetchAuditEventCodes(): Promise<string[]> { return request('/api/v1/audit-logs/event-codes') }

/* ---------- M4-14 Neo4j 连接管理 ---------- */
export function fetchGraphConnections(): Promise<GraphConnectionDto[]> {
  return request<GraphConnectionDto[]>('/api/v1/graph-connections')
}

export async function deleteAuditLog(logId: number): Promise<void> {
  await request(`/api/v1/audit-logs/${logId}`, { method: 'DELETE' })
}

export function deleteAuditLogsBatch(criteria: { start?: string; end?: string; createdBy?: string }): Promise<{ deleted: number }> {
  return request<{ deleted: number }>('/api/v1/audit-logs/delete-batch', {
    method: 'POST',
    body: criteria,
  })
}


export function createGraphConnection(body: GraphConnectionCreateBody): Promise<GraphConnectionDto> {
  return request<GraphConnectionDto>('/api/v1/graph-connections', { method: 'POST', body })
}

export function updateGraphConnection(
  id: number,
  body: GraphConnectionPatchBody,
): Promise<GraphConnectionDto> {
  return request<GraphConnectionDto>(`/api/v1/graph-connections/${id}`, { method: 'PUT', body })
}

export function activateGraphConnection(id: number): Promise<GraphConnectionDto> {
  return request<GraphConnectionDto>(`/api/v1/graph-connections/${id}/activate`, { method: 'POST' })
}

export function deleteGraphConnection(id: number): Promise<{ connectionId: number; deleted: boolean }> {
  return request(`/api/v1/graph-connections/${id}`, { method: 'DELETE' })
}

export function testGraphConnectionParams(
  body: GraphConnectionProbeBody,
): Promise<GraphConnectionTestResult> {
  return request<GraphConnectionTestResult>('/api/v1/graph-connections/test', { method: 'POST', body })
}

export function testGraphConnection(id: number): Promise<GraphConnectionDto & { test: GraphConnectionTestResult }> {
  return request(`/api/v1/graph-connections/${id}/test`, { method: 'POST' })
}

/* ---------- 菜单与导航 ---------- */
export function fetchMenus(): Promise<AdminRow[]> { return request('/api/v1/menus') }
export function fetchMenuNav(): Promise<AdminRow[]> { return request('/api/v1/menus/nav') }
export function fetchMenuCatalog(): Promise<AdminRow[]> { return request('/api/v1/menus/catalog') }
export function updateMenu(id: number, body: { label?: string; sortOrder?: number; requiredPermission?: string | null; visible?: boolean; expectedRevision?: number; touchPermission?: boolean }): Promise<AdminRow> {
  return request(`/api/v1/menus/${id}`, { method: 'PATCH', body })
}

/* ---------- 风险预测（M4-05） ---------- */
export function fetchMetricDefinitions(enabled?: boolean): Promise<MetricDefinitionDto[]> {
  const q = enabled === undefined ? '' : `?enabled=${enabled}`
  return request<MetricDefinitionDto[]>(`/api/v1/metrics/definitions${q}`)
}

export function fetchRiskIndicators(): Promise<RiskIndicatorDto[]> {
  return request<RiskIndicatorDto[]>('/api/v1/risk-indicators')
}

export function createRiskIndicator(body: RiskIndicatorBody): Promise<RiskIndicatorDto> {
  return request<RiskIndicatorDto>('/api/v1/risk-indicators', { method: 'POST', body })
}

export function updateRiskIndicator(
  id: number, body: RiskIndicatorPatchBody,
): Promise<RiskIndicatorDto> {
  return request<RiskIndicatorDto>(`/api/v1/risk-indicators/${id}`, { method: 'PATCH', body })
}

export function runRiskIndicator(id: number): Promise<RiskRunResultDto> {
  return request<RiskRunResultDto>(`/api/v1/risk-indicators/${id}/run`, { method: 'POST' })
}

export function fetchRiskForecasts(params: {
  status?: string
  indicatorId?: number
  assetId?: number
  limit?: number
} = {}): Promise<RiskForecastDto[]> {
  const q = new URLSearchParams()
  if (params.status) q.set('status', params.status)
  if (params.indicatorId) q.set('indicator_id', String(params.indicatorId))
  if (params.assetId) q.set('asset_id', String(params.assetId))
  q.set('limit', String(params.limit ?? 200))
  return request<RiskForecastDto[]>(`/api/v1/risk-forecasts?${q.toString()}`)
}

export function evaluateRiskForecasts(): Promise<RiskEvaluateResultDto> {
  return request<RiskEvaluateResultDto>('/api/v1/risk-forecasts/evaluate', { method: 'POST' })
}
interface WebhookRow { webhookSourceId: number; name: string; code: string; publish: boolean; status: string }


export function fetchGraphWebhooks(): Promise<{ data: WebhookRow[] }> {
  return request<{ data: WebhookRow[] }>('/api/v1/topology/webhook-sources')
}

export function createGraphWebhook(body: {
  name: string; code: string; mapping: Record<string, unknown>; publish: boolean
}): Promise<{ data: WebhookRow & { token: string } }> {
  return request<{ data: WebhookRow & { token: string } }>('/api/v1/topology/webhook-sources', {
    method: 'POST', body,
  })
}

export function deleteGraphWebhook(id: number): Promise<void> {
  return request(`/api/v1/topology/webhook-sources/${id}`, { method: 'DELETE' })
}


export function fetchGraphWebhookLastPayload(id: number): Promise<{ data: unknown }> {
  return request<{ data: unknown }>(`/api/v1/topology/webhook-sources/${id}/last-payload`)
}

export function updateGraphWebhookMapping(id: number, mapping: Record<string, unknown>): Promise<unknown> {
  return request(`/api/v1/topology/webhook-sources/${id}/mapping`, {
    method: 'PUT', body: { mapping },
  })
}


export function suggestWebhookMappingAi(sample: unknown): Promise<{ data: {
  path: string; from_field: string; to_field: string; type_field: string;
  type: string; asset_type: string; confidence: string; notes: string;
  valid: boolean; fields: string[]; rows: number
} }> {
  return request('/api/v1/topology/webhook-sources/ai-mapping', {
    method: 'POST', body: { sample },
  })
}


export function setDefaultModelRoute(routeId: number): Promise<unknown> {
  return request(`/api/v1/model-routes/${routeId}/set-default`, { method: 'POST' })
}


export function fetchKnowledgeChunks(docVersionId: string, page: number, size: number) {
  return request<KnowledgeChunkPageDto>(
    `/api/v1/knowledge/documents/${encodeURIComponent(docVersionId)}/chunks?page=${page}&page_size=${size}`,
  )
}
