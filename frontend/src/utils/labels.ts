/* 统一的中文标签映射。
 * 原则：后端枚举语义不变（仍是 ACTIVE / SUCCESS 等），只在前端展示层翻译。
 * 各业务域复用值（如 ACTIVE）含义不同，因此按域拆表，页面选用对应表；
 * COMMON_STATUS_LABELS 仅作为兜底。
 * 新增枚举值时必须同步本文件，并在「代码地图.md」登记。 */

/** 通用状态兜底 */
export const COMMON_STATUS_LABELS: Record<string, string> = {
  ACTIVE: '启用',
  DISABLED: '停用',
  ENABLED: '启用',
  LOCKED: '已锁定',
  DRAFT: '草稿',
  PUBLISHED: '已发布',
  READY: '就绪',
  SUPERSEDED: '已被替代',
  SUCCESS: '成功',
  SUCCEEDED: '成功',
  FAILED: '失败',
  PARTIAL: '部分成功',
  DENIED: '拒绝',
  PENDING: '待处理',
  RUNNING: '运行中',
  RETRYING: '重试中',
  CANCELED: '已取消',
  CANCELLED: '已取消',
  EXPIRED: '已过期',
  REVOKED: '已吊销',
  MERGED: '已合并',
  UNKNOWN: '未知',
  NA: '不适用',
}

/** 用户状态 */
export const USER_STATUS_LABELS: Record<string, string> = {
  ACTIVE: '启用',
  LOCKED: '已锁定',
  DISABLED: '停用',
}

/** 事件状态 */
export const INCIDENT_STATUS_LABELS: Record<string, string> = {
  ACTIVE: '处理中',
  PROCESSING: '处理中',
  RECOVERING: '回落确认中',
  RECOVERED: '已恢复',
  CONFIRMED_RECOVERY: '已确认恢复',
  AUTO_CLOSED: '自动关闭',
  CLOSED: '已关闭',
  MERGED: '已合并',
  FAILED: '失败',
}

/** 事件发作（episode）状态 */
export const INCIDENT_EPISODE_STATUS_LABELS: Record<string, string> = {
  OPEN: '发作中',
  RECOVERY_PENDING: '回落确认中',
  RECOVERED: '已恢复',
  MERGED: '已合并',
}

/** 事件严重度 */
export const SEVERITY_LABELS: Record<string, string> = {
  CRITICAL: '紧急',
  HIGH: '高',
  MEDIUM: '中',
  LOW: '低',
  INFO: '提示',
  WARNING: '警告',
}

/** 探针状态 */
export const PROBE_STATUS_LABELS: Record<string, string> = {
  PENDING_REGISTER: '待注册',
  ACTIVE: '在线',
  OFFLINE: '离线',
  UPGRADING: '升级中',
  EXPIRED: '凭据过期',
  REVOKED: '已吊销',
  UNKNOWN: '未知',
}

/** 探针上报类型（probe_report.kind） */
export const PROBE_REPORT_KIND_LABELS: Record<string, string> = {
  METRIC: '采集指标',
  ALERT: '告警',
  RECOVERY: '恢复',
  HEARTBEAT: '心跳',
  UNKNOWN: '未知',
}

/** 任务（作业）状态 */
export const JOB_STATUS_LABELS: Record<string, string> = {
  PENDING: '待执行',
  RUNNING: '执行中',
  RETRYING: '重试中',
  SUCCEEDED: '成功',
  FAILED: '失败',
  CANCELED: '已取消',
  UNKNOWN: '未知',
}

/** 工单状态 */
export const TICKET_STATUS_LABELS: Record<string, string> = {
  CREATED: '已创建',
  PENDING_ASSIGN: '待派单',
  PROCESSING: '处理中',
  RESOLVED: '已解决',
  CLOSED: '已关闭',
  CANCELED: '已取消',
  MATCHED: '已匹配',
  NA: '不适用',
}

/** 风险预测状态 */
export const RISK_STATUS_LABELS: Record<string, string> = {
  ACTIVE: '监控中',
  HIT: '已命中',
  MISSED: '已错过',
  EXPIRED: '已过期',
}

/** 规则版本状态 */
export const RULE_STATUS_LABELS: Record<string, string> = {
  DRAFT: '草稿',
  PUBLISHED: '已发布',
  DISABLED: '已停用',
}

/** 图谱构建 / 投影状态 */
export const GRAPH_STATUS_LABELS: Record<string, string> = {
  BUILDING: '构建中',
  VALIDATING: '校验中',
  READY: '就绪',
  FAILED: '失败',
  ABORTED: '已中止',
  PURGING: '清理中',
  PURGED: '已清理',
  ACTIVE: '已发布',
  SUPERSEDED: '已被替代',
}

/** 图谱连接状态 */
export const GRAPH_CONNECTION_STATUS_LABELS: Record<string, string> = {
  ACTIVE: '启用',
  DISABLED: '停用',
}

/** 知识文档版本状态 */
export const DOC_STATUS_LABELS: Record<string, string> = {
  UPLOADED: '已上传',
  PARSING: '解析中',
  CHUNKING: '分段中',
  INDEXING: '索引中',
  PUBLISHED: '启用',
  FAILED: '失败',
  MANUAL_REVIEW: '待人工复核',
  DEPRECATED: '已下架',
  INDEX_STALE: '索引过期',
}

/** 知识库 / Wiki 数据源状态 */
export const KNOWLEDGE_STATUS_LABELS: Record<string, string> = {
  ACTIVE: '启用',
  DISABLED: '停用',
  REMOVED: '已移除',
}

/** 知识库分级（密级） */
export const KNOWLEDGE_GRADE_LABELS: Record<string, string> = {
  PUBLIC: '公开',
  INTERNAL: '内部',
  CONFIDENTIAL: '机密',
}

/** 知识库分级可选项（表单下拉） */
export const KNOWLEDGE_GRADE_OPTIONS: { value: string; label: string }[] = [
  { value: 'PUBLIC', label: '公开' },
  { value: 'INTERNAL', label: '内部' },
  { value: 'CONFIDENTIAL', label: '机密' },
]

/** 发布记录状态 */
export const RELEASE_STATUS_LABELS: Record<string, string> = {
  READY: '就绪',
  PUBLISHED: '已发布',
  SUPERSEDED: '已被替代',
  ROLLED_BACK: '已回滚',
}

/** 诊断运行状态 */
export const DIAGNOSIS_STATUS_LABELS: Record<string, string> = {
  RUNNING: '分析中',
  SUCCEEDED: '已完成',
  PARTIAL: '部分完成',
  FAILED: '失败',
}

/** 诊断结论置信状态 */
export const VERDICT_STATUS_LABELS: Record<string, string> = {
  CONFIRMED: '已确认',
  SUSPECTED: '疑似',
  INSUFFICIENT: '证据不足',
  MANUAL_REQUIRED: '需人工判断',
  NORMAL: '正常',
}

/** 密钥 / API Key 状态 */
export const CREDENTIAL_STATUS_LABELS: Record<string, string> = {
  ACTIVE: '有效',
  EXPIRED: '已过期',
  REVOKED: '已吊销',
  DISABLED: '停用',
}

/** 图谱构建前的资产匹配动作 */
export const ASSET_MATCH_ACTION_LABELS: Record<string, string> = {
  REUSE: '复用已有资产',
  NEW: '新建资产',
}

/** 规则回放结论 */
export const RULE_VERDICT_LABELS: Record<string, string> = {
  TRUE: '命中',
  FALSE: '未命中',
  UNKNOWN: '证据不足',
}

/** 智能体工具调用状态 */
export const TOOL_STATUS_LABELS: Record<string, string> = {
  OK: '成功',
  SUCCEEDED: '成功',
  FAILED: '失败',
  DENIED: '已拒绝',
  TIMEOUT: '超时',
  RUNNING: '执行中',
}

/** 事实卡证据条目状态（SUPPORT / MISSING 等） */
export const EVIDENCE_STATE_LABELS: Record<string, string> = {
  SUPPORT: '已支持',
  PRESENT: '已支持',
  MISSING: '缺失',
  PARTIAL: '部分支持',
  UNKNOWN: '未知',
  STALE: '已过期',
}

/** 证据完整度 */
export const COMPLETENESS_LABELS: Record<string, string> = {
  COMPLETE: '完整',
  PARTIAL: '部分缺失',
  UNKNOWN: '未知',
}

/** 知识文档类型 */
export const DOC_TYPE_LABELS: Record<string, string> = {
  PDF: 'PDF',
  WORD: 'Word',
  EXCEL: 'Excel',
  HTML: 'HTML',
  MD: 'Markdown',
  WIKI: 'Wiki 页面',
  CASE: '案例',
}

/** 数据源增量同步模式 */
export const SYNC_MODE_LABELS: Record<string, string> = {
  KEYSET: '复合游标增量',
  FULL: '全量对比',
  INCREMENTAL: '增量',
}

/** 校验提示级别（规则可视化 / 表单校验） */
export const ISSUE_SEVERITY_LABELS: Record<string, string> = {
  error: '错误',
  warning: '警告',
  info: '提示',
  high: '高',
  critical: '严重',
}

/** 连通性测试结果 */
export const TEST_RESULT_LABELS: Record<string, string> = {
  OK: '通过',
  FAILED: '失败',
  SKIPPED: '已跳过',
}

/** 图谱关系类型（与后端 RELATION_TYPES 一致） */
export const RELATION_TYPE_LABELS: Record<string, string> = {
  DEPENDS_ON: '依赖',
  CALLS: '调用',
  DEPLOYED_ON: '部署于',
  CONTAINS: '包含',
  CONNECTS_TO: '连接',
}

/** 图谱节点类型（首期六类） */
export const ASSET_TYPE_LABELS: Record<string, string> = {
  BusinessSystem: '业务系统',
  Application: '应用',
  Service: '服务',
  Host: '主机',
  DatabaseInstance: '数据库实例',
  Middleware: '中间件',
}

/** 关系接入来源状态 */
export const RELATION_SOURCE_STATUS_LABELS: Record<string, string> = {
  ACTIVE: '启用',
  DISABLED: '停用',
}

/** 取标签：命中返回中文，未命中回退原值（避免空白） */
export function labelOf(map: Record<string, string>, value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  const key = String(value)
  return map[key] ?? key
}

/** 审计事件码 → 中文名 */
export const EVENT_CODE_LABELS: Record<string, string> = {
  // 登录与会话
  authn_login_success: '登录成功',
  authn_login_failed: '登录失败',
  authn_account_locked: '账号锁定',
  authn_logout: '退出登录',
  authz_denied: '权限校验拒绝',
  // 授权与账号
  authz_grant_changed: '资源授权变更',
  authz_service_grant_changed: '服务授权变更',
  authz_role_perm_changed: '角色权限变更',
  authz_user_role_changed: '用户角色变更',
  authz_role_changed: '角色变更',
  identity_org_moved: '组织迁移',
  identity_user_changed: '用户变更',
  identity_org_changed: '组织变更',
  sys_menu_changed: '菜单变更',
  CREDENTIAL_CREATE: '创建凭据',
  CREDENTIAL_DELETE: '删除凭据',
  // 数据源与 SQL 模板
  DATASOURCE_CREATE: '新建数据源',
  DATASOURCE_UPDATE: '修改数据源',
  DATASOURCE_DELETE: '删除数据源',
  DATASOURCE_TEST_DRYRUN: '数据源连通性预检',
  DATASOURCE_TEST: '数据源连通性测试',
  DATASOURCE_PREVIEW_DENIED: '数据预览被拒绝',
  DATASOURCE_SYNC: '数据源增量同步',
  DATASOURCE_SYNC_DENIED: '增量同步被拒绝',
  DATASOURCE_EGRESS_DENIED: '出站访问被拒绝',
  DATASOURCE_SQL_TEMPLATE_CREATE: '新建 SQL 模板',
  DATASOURCE_SQL_TEMPLATE_UPDATE: '修改 SQL 模板',
  DATASOURCE_SQL_TEMPLATE_DELETE: '删除 SQL 模板',
  DATASOURCE_SQL_TEMPLATE_QUERY: '执行 SQL 模板',
  DATASOURCE_FREE_QUERY: '智能体自主查询',
  // 事件
  incident_transition: '事件状态流转',
  incident_split: '事件拆分',
  incident_merge: '事件合并',
  incident_review: '事件复核',
  // 知识库
  knowledge_index_stale: '知识索引过期',
  knowledge_set_created: '新建知识集',
  knowledge_set_updated: '修改知识集',
  knowledge_set_deleted: '删除知识集',
  knowledge_set_member_added: '知识集新增成员',
  knowledge_set_member_removed: '知识集移除成员',
  knowledge_wiki_source_created: '新建 Wiki 数据源',
  knowledge_wiki_source_updated: '修改 Wiki 数据源',
  knowledge_wiki_source_status: 'Wiki 数据源状态变更',
  knowledge_wiki_sync: 'Wiki 同步',
  knowledge_case_ingested: '案例入库',
  knowledge_deprecate: '知识弃用',
  knowledge_chunk_config_updated: '知识分段配置更新',
  // 模型
  model_provider_created: '新建模型供应商',
  model_provider_updated: '修改模型供应商',
  model_provider_deleted: '删除模型供应商',
  model_provider_tested: '模型供应商连通性测试',
  model_config_created: '新建模型',
  model_config_updated: '修改模型',
  model_config_deleted: '删除模型',
  model_route_created: '新建能力路由',
  model_route_deleted: '删除能力路由',
  // 探针
  probe_register_token_issue: '签发探针注册令牌',
  probe_register_token_resign: '重签探针注册令牌',
  probe_registered: '探针注册',
  probe_revoked: '探针吊销',
  probe_offline: '探针离线',
  probe_recovered: '探针恢复',
  probe_credential_expired: '探针凭据过期',
  probe_upgrade_started: '探针升级开始',
  probe_upgrade_finished: '探针升级完成',
  probe_deleted: '删除探针',
  probe_buffer_dropped: '探针缓冲丢弃',
  probe_buffer_reconciled: '探针缓冲对账',
  // 工单
  work_order_transition: '工单状态流转',
  ticket_target_created: '新建工单投递目标',
  ticket_target_updated: '修改工单投递目标',
  ticket_external_sync: '工单外部同步',
  // 图谱
  graph_connection_created: '新建图谱连接',
  graph_connection_updated: '修改图谱连接',
  graph_connection_activated: '启用图谱连接',
  graph_connection_deleted: '删除图谱连接',
  graph_connection_tested: '图谱连接测试',
  graph_build_ready: '图谱构建就绪',
  graph_build_failed: '图谱构建失败',
  graph_build_published: '图谱发布',
  graph_build_aborted: '图谱构建中止',
  graph_build_purged: '图谱清理',
  graph_relation_source_create: '新建图谱关系接入',
  graph_relation_source_update: '修改图谱关系接入',
  graph_relation_source_delete: '删除图谱关系接入',
  graph_relation_source_preview: '预览图谱关系接入',
  // 发布
  release_activated: '发布版本激活',
  release_rolled_back: '发布版本回滚',
  // 对话
  conversation_policy_updated: '对话策略更新',
  user_preference_set: '设置用户偏好',
  user_preference_deleted: '删除用户偏好',
  // 开放接口
  openapi_key_created: '签发 API Key',
  openapi_key_revoked: '吊销 API Key',
  openapi_embed_token_issued: '签发内嵌令牌',
  openapi_embed_token_revoked: '吊销内嵌令牌',
  // 容器发布（暂缓模块，保留映射）
  container_project_created: '新建容器项目',
  deployment_created: '新建部署',
  deployment_approved: '部署审批通过',
  deployment_started: '部署开始',
  deployment_finished: '部署完成',
  deployment_rolled_back: '部署回滚',
  deployment_canceled: '部署取消',
}

/** 审计主体类型 */
export const SUBJECT_TYPE_LABELS: Record<string, string> = {
  USER: '用户',
  ROLE: '角色',
  SYSTEM: '系统',
  PROBE: '探针',
  WORK_ORDER: '工单',
  API_KEY: '接口密钥',
  EMBED: '内嵌令牌',
  ORGANIZATION: '组织',
  ORG: '组织',
  MENU: '菜单',
  CONTAINER: '容器',
  KNOWLEDGE: '知识库',
}

/** 审计对象类型（大小写混用，统一小写归一后匹配） */
export const OBJECT_TYPE_LABELS: Record<string, string> = {
  datasource: '数据源',
  sql_query_template: 'SQL 模板',
  role: '角色',
  user: '用户',
  sys_user: '用户',
  organization: '组织',
  org: '组织',
  incident: '事件',
  ticket: '工单',
  work_order: '工单',
  knowledge_document: '知识文档',
  knowledge_set: '知识集',
  knowledge_wiki_source: 'Wiki 数据源',
  probe: '探针',
  graph_connection: '图谱连接',
  graph_build: '图谱构建',
  graph_relation_source: '关系接入',
  rule_version: '规则版本',
  rule_set: '规则集',
  assistant_config: '智能体配置',
  tool_set: '工具集',
  asset_scope: '资产范围',
  model_provider: '模型供应商',
  model_config: '模型',
  model_route: '能力路由',
  credential: '凭据',
  api_key: 'API Key',
  embed_token: '内嵌令牌',
  menu: '菜单',
  release: '发布版本',
  container_project: '容器项目',
  deployment: '部署',
  preference: '用户偏好',
  conversation_policy: '对话策略',
  sys_session: '会话',
  sys_menu: '菜单',
  sys_role_permission: '角色权限',
  sys_user_role: '用户角色',
  sys_org: '组织',
  sys_role: '角色',
  outbox: '投递队列',
  job: '任务',
}

export function eventCodeLabel(code: unknown): string {
  return labelOf(EVENT_CODE_LABELS, code)
}

/** 内置工具中文名（工具集勾选与展示统一用中文，提交仍用英文 code）。 */
export const TOOL_LABELS: Record<string, string> = {
  'incident.search': '事件查询',
  'incident.get': '事件详情',
  'evidence.get': '证据摘要',
  'ticket.search': '工单查询',
  'knowledge.search': '知识库检索',
  'metric.query': '指标查询',
  'rule.list': '规则清单',
  'rule.get': '规则详情',
  'graph.query': '图谱查询',
  'datasource.sql_template': 'SQL 模板查询',
  'datasource.list_tables': '数据库表清单',
  'datasource.list_columns': '数据库字段查看',
  'datasource.query': '数据库自由查询（只读）',
}

/** 工具集可选工具（顺序即展示顺序）。 */
export const TOOL_OPTIONS: { code: string; label: string }[] = Object.entries(TOOL_LABELS)
  .map(([code, label]) => ({ code, label }))

export function toolLabel(code: unknown): string {
  const raw = String(code ?? '')
  return TOOL_LABELS[raw] ?? raw
}

/** 资产发现渠道 → 中文 */
export const ASSET_ORIGIN_LABELS: Record<string, string> = {
  PROBE: '探针采集',
  DATASOURCE: '数据源接入',
  ALERT: '告警归集',
  CMDB: 'CMDB 导入',
  MANUAL: '手工登记',
}

export function assetTypeLabel(value: unknown): string {
  return labelOf(ASSET_TYPE_LABELS, value)
}

export function assetOriginLabel(value: unknown): string {
  return labelOf(ASSET_ORIGIN_LABELS, value)
}

export function objectTypeLabel(type: unknown): string {
  if (type === null || type === undefined || type === '') return '—'
  const raw = String(type)
  return OBJECT_TYPE_LABELS[raw] ?? OBJECT_TYPE_LABELS[raw.toLowerCase()] ?? raw
}
