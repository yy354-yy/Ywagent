import { createRouter, createWebHistory } from 'vue-router'
import { getToken } from '@/api/client'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'chat', component: () => import('@/views/ChatView.vue') },
    // 「配置总览」已移除（入口重复、内容易过时）；旧书签回到对话首页。
    { path: '/system', redirect: '/' },
    { path: '/system-admin/users', name: 'system-admin-users', component: () => import('@/views/UsersView.vue'), meta: { title: '用户管理', group: '系统配置', capability: '用户账号、状态、组织归属与登录控制' } },
    { path: '/system-admin/organizations', name: 'system-admin-organizations', component: () => import('@/views/OrganizationsView.vue'), meta: { title: '组织管理', group: '系统配置', capability: '组织树、部门关系与数据范围' } },
    { path: '/system-admin/roles', name: 'system-admin-roles', component: () => import('@/views/RolesView.vue'), meta: { title: '角色与权限', group: '系统配置', capability: '角色、权限码和用户授权关系' } },
    { path: '/system-admin/audit-logs', name: 'system-admin-audit-logs', component: () => import('@/views/AuditLogsView.vue'), meta: { title: '操作日志', group: '系统配置', capability: '配置变更、发布、外部写操作与登录审计查询' } },
    { path: '/system-admin/menus', name: 'system-admin-menus', component: () => import('@/views/MenusView.vue'), meta: { title: '菜单管理', group: '系统配置', capability: '菜单树、路由、图标和角色可见范围' } },
    { path: '/graph-config', name: 'graph-config', component: () => import('@/views/GraphConnectionsView.vue'), meta: { title: '数据源管理', group: '通用配置', capability: 'Neo4j 连接、连通性检查和运行期默认连接切换', backend: '已接入 GET/POST/PUT /graph-connections 与存前试连' } },
    // SQL 模板菜单已撤：智能体改用「数据源 → 自主查询」工具；旧书签回到数据库管理。
    { path: '/sql-templates', redirect: '/datasources' },
    { path: '/risk', name: 'risk', component: () => import('@/views/RiskView.vue'), meta: { title: '风险预测', group: '通用配置', capability: '指标趋势外推、预计触线时间与命中回判' } },
    // 资产域已下线（M4-56）；旧书签回到数据源管理。
    { path: '/assets', redirect: '/datasources' },
    { path: '/service-authorization', redirect: '/system-admin/roles' },
    {
      path: '/incidents',
      name: 'incident-list',
      component: () => import('@/views/IncidentsListView.vue'),
    },
    {
      path: '/incidents/:id',
      name: 'incident-detail',
      component: () => import('@/views/IncidentDetailView.vue'),
    },
    // 工单菜单已下线（M4-55）：旧书签回到事件中心。
    { path: '/tickets', redirect: '/incidents' },
    {
      path: '/jobs',
      name: 'jobs',
      component: () => import('@/views/JobsView.vue'),
    },
    {
      path: '/datasources',
      name: 'datasources',
      component: () => import('@/views/DatasourcesView.vue'),
    },
    {
      path: '/datasources/ingest',
      name: 'datasources-ingest',
      component: () => import('@/views/IngestSourcesView.vue'),
      meta: { title: '数据源管理', group: '通用配置' },
    },
    {
      path: '/rules',
      name: 'rules',
      component: () => import('@/views/RulesView.vue'),
    },
    {
      path: '/topology',
      name: 'topology',
      component: () => import('@/views/TopologyView.vue'),
    },
    {
      path: '/knowledge',
      name: 'knowledge',
      component: () => import('@/views/KnowledgeView.vue'),
    },
    {
      path: '/knowledge-clean',
      name: 'knowledge-clean',
      component: () => import('@/views/KnowledgeCleanView.vue'),
    },
    {
      path: '/knowledge-pipeline',
      name: 'knowledge-pipeline',
      component: () => import('@/views/KnowledgePipelineView.vue'),
      meta: { title: '知识流水线' },
    },
    {
      path: '/knowledge-sets',
      redirect: '/knowledge',
    },
    {
      path: '/assistant-config',
      name: 'assistant-config',
      component: () => import('@/views/AssistantConfigView.vue'),
    },
    {
      path: '/reports',
      name: 'reports',
      component: () => import('@/views/ReportsView.vue'),
    },
    {
      path: '/probes',
      name: 'probes',
      component: () => import('@/views/ProbesView.vue'),
    },
    {
      path: '/containers',
      name: 'containers',
      component: () => import('@/views/ContainersView.vue'),
    },
    {
      path: '/models',
      name: 'models',
      component: () => import('@/views/ModelsView.vue'),
    },
    {
      path: '/conversations',
      name: 'conversations',
      component: () => import('@/views/ConversationsView.vue'),
    },
    // 「对话管理」已并入「智能体配置」；旧书签统一跳转过去。
    { path: '/conversation-config', redirect: '/assistant-config' },
    {
      path: '/interfaces',
      name: 'interfaces',
      component: () => import('@/views/InterfacesView.vue'),
    },
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { public: true },
    },
    /* ---- 开发预览（后续可下线） ---- */
    {
      path: '/dev/preview',
      name: 'dev-preview',
      component: () => import('@/views/dev/DevPreviewView.vue'),
      meta: { public: true, dev: true },
    },
    {
      path: '/dev/list',
      name: 'dev-list',
      component: () => import('@/views/dev/DevListDemo.vue'),
      meta: { public: true, dev: true },
    },
    {
      path: '/dev/detail',
      name: 'dev-detail',
      component: () => import('@/views/dev/DevDetailDemo.vue'),
      meta: { public: true, dev: true },
    },
    {
      path: '/dev/form',
      name: 'dev-form',
      component: () => import('@/views/dev/DevFormDemo.vue'),
      meta: { public: true, dev: true },
    },
  ],
})

/* 路由守卫：无 token 访问业务页跳 /login（/dev/* 为开发预览，公开） */
router.beforeEach((to) => {
  if (to.meta.public) return true
  if (!getToken()) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  return true
})
