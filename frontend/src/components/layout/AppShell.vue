<script setup lang="ts">
/* 黑珍珠外壳：舞台 → 深色外框 → 悬浮导航轨 + 工作区
 * 导航分两域：工作空间（对话）与管理中心（事件/任务/配置）；工单已下线。
 * 菜单可见性仍由后端 /menus/nav 按权限码下发，失败回退全量静态导航。 */
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppIcon from '@/components/icons/AppIcon.vue'
import { Trash2 } from 'lucide-vue-next'
import { ApiClientError, request } from '@/api/client'
import { useActionConfirm } from '@/composables/useActionConfirm'
import { fetchConversations, fetchConversationMessages, fetchMenuNav } from '@/api/endpoints'
import type { ConversationSummaryDto } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { useSessionStore } from '@/stores/session'
import GlobalToast from '@/components/ui/GlobalToast.vue'
import {
  installHoverLift,
  installPressFeedback,
  overlayEnter,
  overlayLeave,
  pageEnter,
  pageLeave,
  playShellEntrance,
  slideThumb,
} from '@/composables/motion'

type NavItem = { label: string; to: string; icon: string; routes: string[] }
type Zone = 'workspace' | 'manage'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const session = useSessionStore()

const frame = ref<HTMLElement | null>(null)
const contentEl = ref<HTMLElement | null>(null)
const navEl = ref<HTMLElement | null>(null)
const thumb = ref<HTMLElement | null>(null)
const mobile = ref(false)
const chatSubmitting = ref(false)
const busy = computed(() => chatSubmitting.value || session.runStatus === 'running')
const chatRailCollapsed = computed(() => mobile.value || railCollapsed.value)
const compact = computed(() => !mobile.value && railCollapsed.value)
const railClose = ref<HTMLButtonElement>()
const searchEl = ref<HTMLInputElement>()
const searchText = ref('')
const searchTerm = ref('')
const displayName = computed(() => auth.me?.displayName || auth.me?.username || '当前用户')
provide('chatSubmitting', chatSubmitting)
provide('toggleChatRail', toggleRail)
provide('chatRailCollapsed', chatRailCollapsed)
watch(searchText, (value, _, cleanup) => {
  const timer = window.setTimeout(() => { searchTerm.value = value.trim().toLowerCase() }, 160)
  cleanup(() => clearTimeout(timer))
})
const mobileOpen = ref(false)
const railCollapsed = ref(localStorage.getItem('ywagent.nav.collapsed') === '1')
const paletteOpen = ref(false)
const paletteQuery = ref('')
const paletteIndex = ref(0)
const paletteInput = ref<HTMLInputElement | null>(null)
const userMenuOpen = ref(false)
const userChip = ref<HTMLElement | null>(null)
const userPop = ref<HTMLElement | null>(null)

import { isLight, toggleTheme } from '@/composables/usePearlTheme'
const STORE_KEY = 'ywagent.nav.zone'

/* 工作空间只放“新建对话”；历史会话作为留存日志放进管理中心（系统管理）。 */
const workspace: NavItem[] = [
  { label: '新建对话', to: '/', icon: 'plus', routes: ['chat'] },
]

const runtimeItems: NavItem[] = [
  { label: '事件中心', to: '/incidents', icon: 'alert', routes: ['incident-list', 'incident-detail'] },
  { label: '任务中心', to: '/jobs', icon: 'git', routes: ['jobs'] },
  { label: '风险预测', to: '/risk', icon: 'activity', routes: ['risk'] },
]
const knowledgeItems: NavItem[] = [
  { label: '知识库', to: '/knowledge', icon: 'doc', routes: ['knowledge'] },
  { label: '知识加工', to: '/knowledge-clean', icon: 'git', routes: ['knowledge-clean'] },
  { label: '知识流水线', to: '/knowledge-pipeline', icon: 'git', routes: ['knowledge-pipeline'] },
  { label: '模型配置', to: '/models', icon: 'brain', routes: ['models'] },
  { label: '智能体配置', to: '/assistant-config', icon: 'send', routes: ['assistant-config'] },
]
const dataItems: NavItem[] = [
  { label: '数据源管理', to: '/datasources', icon: 'server', routes: ['datasources', 'datasources-ingest', 'graph-config'] },
  { label: '探针管理', to: '/probes', icon: 'probe', routes: ['probes'] },
  { label: '容器管理', to: '/containers', icon: 'box', routes: ['containers'] },
  { label: '接口管理', to: '/interfaces', icon: 'key', routes: ['interfaces'] },
]
const businessItems: NavItem[] = [
  { label: '规则构建', to: '/rules', icon: 'git', routes: ['rules'] },
  { label: '图谱构建', to: '/topology', icon: 'topo', routes: ['topology'] },
]
const systemItems: NavItem[] = [
  { label: '用户管理', to: '/system-admin/users', icon: 'users', routes: ['system-admin-users'] },
  { label: '组织管理', to: '/system-admin/organizations', icon: 'node', routes: ['system-admin-organizations'] },
  { label: '角色与权限', to: '/system-admin/roles', icon: 'key', routes: ['system-admin-roles'] },
  { label: '历史会话', to: '/conversations', icon: 'history', routes: ['conversations'] },
  { label: '操作日志', to: '/system-admin/audit-logs', icon: 'history', routes: ['system-admin-audit-logs'] },
  { label: '菜单管理', to: '/system-admin/menus', icon: 'table', routes: ['system-admin-menus'] },
]
const manageItems: NavItem[] = [
  ...runtimeItems, ...knowledgeItems, ...dataItems, ...businessItems, ...systemItems,
]
const allItems = [...workspace, ...manageItems]

const routeName = computed(() => String(route.name ?? ''))
const routePath = computed(() => route.path)
const isWorkspaceRoute = computed(() => routePath.value === '/')

const roleText = computed(() => {
  const codes = (auth.me?.roles ?? []).filter((r) => !String(r).startsWith('MIGRATED_'))
  return codes.join(' · ') || auth.me?.username || ''
})
const zone = ref<Zone>(isWorkspaceRoute.value ? 'workspace' : 'manage')

const allowedRoutes = ref<Set<string> | null>(null)
function visible(items: NavItem[]): NavItem[] {
  if (!allowedRoutes.value) return []
  const allow = allowedRoutes.value
  return items.filter((item) => allow.has(item.to))
}
const groups = computed(() => {
  if (zone.value === 'workspace') {
    return [{ key: 'work', label: '', items: visible(workspace) }]
  }
  return [
    { key: 'runtime', label: '运行与处置', items: visible(runtimeItems) },
    { key: 'knowledge', label: '知识与智能', items: visible(knowledgeItems) },
    { key: 'data', label: '数据与接入', items: visible(dataItems) },
    { key: 'business', label: '业务配置', items: visible(businessItems) },
    { key: 'system', label: '系统管理', items: visible(systemItems) },
  ].filter((g) => g.items.length > 0)
})

const currentItem = computed(() =>
  allItems.find((item) => item.to === routePath.value || item.routes.includes(routeName.value)),
)
const pageTitle = computed(() => currentItem.value?.label ?? (route.meta.title as string | undefined) ?? '智能运维助手')
const zoneAction = computed(() => zone.value === 'workspace' ? '管理中心' : '返回对话')
const groupLabel = computed(() => (zone.value === 'manage' ? '管理中心' : '工作空间'))
const statusText = computed(() => ({
  idle: '空闲',
  running: '分析中',
  completed: '已完成',
  failed: '失败',
  canceled: '已取消',
}[session.runStatus]))
const isActive = (item: NavItem) =>
  item.routes.includes(routeName.value) && !(routeName.value === 'chat' && session.sessionId)

function syncThumb(instant = false) {
  const target = navEl.value?.querySelector<HTMLElement>('.nav-item.is-active') ?? null
  if (thumb.value) thumb.value.style.opacity = target ? '1' : '0'
  slideThumb(thumb.value, target, 'y', instant)
}

function setZone(next: Zone) {
  if (next === 'manage' && !visible(manageItems).length) return
  if (zone.value !== next) {
    zone.value = next
    localStorage.setItem(STORE_KEY, next)
    nextTick(() => syncThumb())
  }
  if (next === 'workspace') {
    if (!isWorkspaceRoute.value) go('/')
    return
  }
  if (isWorkspaceRoute.value) {
    const first = visible(manageItems)[0]
    if (first) go(first.to)
  }
}

function go(path: string) {
  mobileOpen.value = false
  paletteOpen.value = false
  if (route.path !== path) void router.push(path)
}

const paletteItems = computed(() => {
  const q = paletteQuery.value.trim().toLowerCase()
  const list = visible(allItems)
  if (!q) return list
  return list.filter((i) => i.label.toLowerCase().includes(q) || i.to.toLowerCase().includes(q))
})

function openPalette() {
  paletteOpen.value = true
  paletteQuery.value = ''
  paletteIndex.value = 0
  nextTick(() => paletteInput.value?.focus())
}

function onPaletteKey(e: KeyboardEvent) {
  const n = paletteItems.value.length
  if (e.key === 'Escape') { paletteOpen.value = false; return }
  if (e.key === 'ArrowDown') { e.preventDefault(); paletteIndex.value = (paletteIndex.value + 1) % Math.max(n, 1) }
  else if (e.key === 'ArrowUp') { e.preventDefault(); paletteIndex.value = (paletteIndex.value - 1 + Math.max(n, 1)) % Math.max(n, 1) }
  else if (e.key === 'Enter') {
    const item = paletteItems.value[paletteIndex.value]
    if (item) go(item.to)
  }
}

function toggleUserMenu() {
  if (userMenuOpen.value) { closeUserMenu(); return }
  userMenuOpen.value = true
  nextTick(() => {
    if (!userMenuOpen.value) return
    const rect = userChip.value?.getBoundingClientRect()
    if (rect && userPop.value && isWorkspaceRoute.value) {
      const menu = userPop.value
      menu.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - menu.offsetWidth - 8)) + 'px'
      menu.style.top = Math.max(8, rect.top - menu.offsetHeight - 8) + 'px'
      menu.querySelector('button')?.focus()
    } else if (rect && userPop.value) {
      userPop.value.style.top = `${rect.bottom + 8}px`
      userPop.value.style.right = `${window.innerWidth - rect.right}px`
    }
    document.addEventListener('pointerdown', onOutside, true)
  })
}
function onOutside(e: PointerEvent) {
  const t = e.target as Node
  if (userChip.value?.contains(t) || userPop.value?.contains(t)) return
  closeUserMenu()
}
function closeUserMenu() {
  userMenuOpen.value = false
  document.removeEventListener('pointerdown', onOutside, true)
}

async function logout() {
  closeUserMenu()
  openEpoch++
  session.reset()
  await auth.logout()
  await router.push('/login')
}
function onNavItem(item: NavItem) {
  mobileOpen.value = false
  if (item.to !== '/') return
  /* 点「新建对话」即清空当前会话；运行中不打断，等用户取消或完成 */
  if (session.runStatus === 'running') return
  session.reset()
}

function newConversation() {
  if (busy.value) return
  openEpoch++
  searchText.value = ''
  session.reset()
  go('/')
  refreshConversations()
}
function focusSearch() {
  closeUserMenu()
  if (mobile.value) mobileOpen.value = true
  else if (compact.value) toggleRail()
  nextTick(() => { searchEl.value?.focus(); searchEl.value?.select() })
}

/* ---- 历史对话（当前用户，DeepSeek 式侧栏） ------------------------------- */
const conversations = ref<ConversationSummaryDto[]>([])
const convLoading = ref(false)
const convError = ref('')
const convTotal = ref(0)
const CONV_PAGE_SIZE = 30
let openEpoch = 0
const retryItem = ref<ConversationSummaryDto>()
function cleanTitle(raw: string) {
  // Older deployments may have saved a truncated serialized attachment instead of the prompt.
  const [body, files] = (raw || '').split(/<user_attachments\b/i)
  const file = files?.match(/【附件：([^】\n]+)】/)?.[1]
  const title = body.replace(/<\/?[a-zA-Z_][^>]*>/g, '').replace(/!?\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/^\s*[>#]+\s*/, '').replace(/\[E?\d+\]/g, '').replace(/\s+/g, ' ').trim()
  return (/^[{[]/.test(title) && /"\w+"\s*:/.test(title)) || /^(file[_-]|[0-9a-f]{8}-[0-9a-f]{4}-)/i.test(title)
    ? '新会话' : title || file || '新会话'
}
let convEpoch = 0

async function loadConversations(reset = true) {
  const epoch = ++convEpoch
  convLoading.value = true
  retryItem.value = undefined
  convError.value = ''
  const pageNo = reset ? 1 : Math.floor(conversations.value.length / CONV_PAGE_SIZE) + 1
  try {
    const page = await fetchConversations(pageNo, CONV_PAGE_SIZE)
    if (epoch !== convEpoch) return
    convTotal.value = page.total
    const items = page.items.map(row => ({ ...row, title: cleanTitle(row.title) }))
    conversations.value = reset ? items : [...conversations.value, ...items]
  } catch (err) {
    if (epoch === convEpoch) convError.value = err instanceof Error ? err.message : '会话列表加载失败'
  } finally {
    if (epoch === convEpoch) convLoading.value = false
  }
}

function refreshConversations() {
  void loadConversations(true)
}

function loadMoreConversations() {
  if (convLoading.value || conversations.value.length >= convTotal.value) return
  void loadConversations(false)
}

function convStamp(item: ConversationSummaryDto): number {
  const raw = item.lastActiveAt || item.createdAt
  const value = raw ? new Date(raw).getTime() : 0
  return Number.isFinite(value) ? value : 0
}

function convTime(item: ConversationSummaryDto, today: boolean) {
  const stamp = convStamp(item)
  if (!stamp) return ''
  const date = new Date(stamp)
  const pad = (n: number) => String(n).padStart(2, '0')
  return today ? pad(date.getHours()) + ':' + pad(date.getMinutes()) : pad(date.getMonth() + 1) + '-' + pad(date.getDate())
}
const clock = ref(new Date())
let rollover: number
function scheduleMidnight() {
  const now = clock.value = new Date()
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1)
  rollover = window.setTimeout(scheduleMidnight, tomorrow.getTime() - now.getTime() + 100)
}
const convGroups = computed(() => {
  const now = clock.value
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const week = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6).getTime()
  const buckets = [
    { key: 'today', label: '今天', items: [] as ConversationSummaryDto[] },
    { key: 'week', label: '最近 7 天', items: [] as ConversationSummaryDto[] },
    { key: 'older', label: '更早', items: [] as ConversationSummaryDto[] },
  ]
  for (const item of conversations.value) {
    if (searchTerm.value && !item.title.toLowerCase().includes(searchTerm.value)) continue
    const stamp = convStamp(item)
    buckets[stamp >= today ? 0 : stamp >= week ? 1 : 2].items.push(item)
  }
  return buckets.filter((bucket) => bucket.items.length > 0)
})

const confirmDelete = useActionConfirm()
const deleting = ref('')
async function deleteConversation(item: ConversationSummaryDto) {
  if (busy.value || deleting.value) return
  const id = item.conversationId
  deleting.value = id
  try {
    const confirmed = await confirmDelete('删除这条对话？',
      `“${item.title}”将从你的历史对话中移除，删除后无法自行恢复。审计记录将保留。`, '确认删除', true)
    if (!confirmed || busy.value || !isWorkspaceRoute.value) return
    openEpoch++
    // Hold the same UI lock as send: prevent opening a stale row or sending into it.
    chatSubmitting.value = true
    try {
      await request(`/api/v1/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' })
    } catch (err) {
      if (!(err instanceof ApiClientError && err.status === 404 && err.details?.resource === 'conversation')) {
        retryItem.value = undefined
        convError.value = err instanceof Error ? err.message : '删除失败，请重试'
        return
      }
    } finally {
      chatSubmitting.value = false
    }
    conversations.value = conversations.value.filter(row => row.conversationId !== id)
    if (session.sessionId === id) session.reset()
    await loadConversations(true)
  } finally {
    deleting.value = ''
  }
}

async function openConversation(item: ConversationSummaryDto) {
  if (busy.value) return
  const epoch = ++openEpoch
  retryItem.value = undefined
  convError.value = ''
  try {
    const rows = await fetchConversationMessages(item.conversationId, 100)
    if (epoch !== openEpoch || busy.value || !isWorkspaceRoute.value) return
    session.loadHistory(item.conversationId, [...rows].reverse(), item.title)
    mobileOpen.value = false
    if (route.path !== '/') go('/')
  } catch (err) {
    if (epoch !== openEpoch) return
    retryItem.value = item
    convError.value = err instanceof Error ? err.message : '会话加载失败'
  }
}

watch(
  [zone, routePath],
  () => {
    if (zone.value === 'workspace' && isWorkspaceRoute.value) void refreshConversations()
  },
  { immediate: true },
)
watch(
  () => session.runStatus,
  (status) => {
    if (zone.value === 'workspace' && ['completed', 'failed', 'canceled'].includes(status)) {
      void refreshConversations()
    }
  },
)
watch(
  () => session.sessionId,
  (id) => {
    if (id && zone.value === 'workspace') void refreshConversations()
  },
)

const mq = window.matchMedia('(max-width: 860px)')
const chatMq = window.matchMedia('(max-width: 1023px)')
const syncMobile = () => {
  mobile.value = isWorkspaceRoute.value ? chatMq.matches : mq.matches
  if (!mobile.value) mobileOpen.value = false
  closeUserMenu()
}
let lastTrigger: HTMLElement | null = null
watch(mobileOpen, (open) => {
  if (!isWorkspaceRoute.value) return
  if (open) {
    lastTrigger = document.activeElement as HTMLElement
    nextTick(() => { if (document.activeElement !== searchEl.value) railClose.value?.focus() })
  } else {
    closeUserMenu()
    nextTick(() => lastTrigger?.focus())
  }
})

function onGlobalKey(e: KeyboardEvent) {
  if (e.defaultPrevented || e.isComposing || document.getElementById('app')?.inert) return
  if (isWorkspaceRoute.value && e.key === 'Tab' && userMenuOpen.value && userPop.value) {
    const buttons = userPop.value.querySelectorAll('button')
    const first = buttons[0], last = buttons[buttons.length - 1]
    if (document.activeElement === (e.shiftKey ? first : last)) {
      e.preventDefault()
      ;(e.shiftKey ? last : first)?.focus()
    }
    return
  }
  if (isWorkspaceRoute.value && !paletteOpen.value && !userMenuOpen.value) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); focusSearch(); return }
    if (e.altKey && e.key.toLowerCase() === 'n') { e.preventDefault(); newConversation(); return }
    if (e.key === 'Escape' && mobileOpen.value) { mobileOpen.value = false; return }
  }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    if (paletteOpen.value) paletteOpen.value = false
    else openPalette()
  }
  if (e.key === 'Escape') {
    if (userMenuOpen.value) userChip.value?.focus()
    paletteOpen.value = false
    closeUserMenu()
  }
}

function toggleRail() {
  if (mobile.value) { mobileOpen.value = !mobileOpen.value; return }
  railCollapsed.value = !railCollapsed.value
  localStorage.setItem('ywagent.nav.collapsed', railCollapsed.value ? '1' : '0')
  nextTick(() => syncThumb(true))
}

watch(routePath, () => {
  openEpoch++
  syncMobile()
  const target: Zone = isWorkspaceRoute.value ? 'workspace' : 'manage'
  if (zone.value !== target) {
    zone.value = target
    localStorage.setItem(STORE_KEY, target)
  }
  mobileOpen.value = false
  nextTick(() => { syncThumb(); contentEl.value?.scrollTo({ top: 0 }) })
}, { immediate: true })
watch(zone, () => nextTick(() => syncThumb(true)))

onMounted(() => {
  syncMobile()
  scheduleMidnight()
  chatMq.addEventListener('change', syncMobile)
  mq.addEventListener('change', syncMobile)
  document.addEventListener('keydown', onGlobalKey)
  installPressFeedback()
  installHoverLift()
  if (frame.value && !isWorkspaceRoute.value) playShellEntrance(frame.value)
  nextTick(() => syncThumb(true))
  if (!auth.me) void auth.fetchMe()
  void fetchMenuNav()
    .then((rows) => {
      /* “新建对话”没有独立菜单行，始终对登录用户可见；其余按后端权限过滤。 */
      const allowed = new Set(['/', ...rows.map((r) => String(r.route))])
      /* 兼容：后端菜单种子尚未包含 /knowledge-pipeline 时，能看知识库/知识加工即可进入知识流水线。 */
      if (allowed.has('/knowledge') || allowed.has('/knowledge-clean')) allowed.add('/knowledge-pipeline')
      allowedRoutes.value = allowed
      nextTick(() => syncThumb(true))
    })
    .catch(() => { allowedRoutes.value = null })
})
onBeforeUnmount(() => {
  clearTimeout(rollover)
  chatMq.removeEventListener('change', syncMobile)
  mq.removeEventListener('change', syncMobile)
  document.removeEventListener('keydown', onGlobalKey)
  closeUserMenu()
})
</script>

<template>
  <div class="stage">
    <div ref="frame" class="app-frame" :class="{ 'is-chat': routeName === 'chat', 'is-collapsed': railCollapsed, 'is-mobile-open': mobileOpen }">
      <span class="frame-sheen" aria-hidden="true" />

      <aside v-if="isWorkspaceRoute" id="chat-rail" class="chat-rail" :class="{ compact }"
        aria-label="会话导航" :inert="mobile && !mobileOpen" :role="mobile ? 'dialog' : undefined"
        :aria-modal="mobile && mobileOpen || undefined">
        <div class="cr-heading">
          <button class="cr-brand" title="智能运维助手 · 返回首页" aria-label="返回首页" :disabled="busy" @click="newConversation">
            <img src="/ops-logo.png" width="44" height="44" alt="" />
            <span v-if="!compact">智能运维助手</span>
          </button>
          <button v-if="!compact" ref="railClose" class="cr-icon" title="收起侧栏" aria-label="收起侧栏" @click="toggleRail">
            <AppIcon :name="mobile ? 'close' : 'chevronLeft'" :size="18" />
          </button>
        </div>
        <button class="cr-create" :disabled="busy" :title="busy ? '请先停止当前任务或等待完成' : '新建对话 (Alt+N)'" aria-label="新建对话" aria-keyshortcuts="Alt+N" @click="newConversation">
          <AppIcon name="plus" :size="20" /><template v-if="!compact">新建对话<kbd>Alt N</kbd></template>
        </button>
        <button v-if="compact" class="cr-icon" title="搜索历史对话 (Ctrl / ⌘ + K)" aria-label="搜索历史对话" @click="focusSearch"><AppIcon name="search" :size="18" /></button>
        <div v-else class="cr-tools">
          <label class="cr-search">
            <AppIcon name="search" :size="17" />
            <input ref="searchEl" v-model="searchText" type="search" placeholder="搜索历史对话…" aria-label="搜索已加载的历史对话" aria-keyshortcuts="Control+K Meta+K" @keydown.esc.stop="searchText = ''; searchEl?.blur()" />
          </label>
          <button class="cr-icon" aria-label="刷新历史对话" title="刷新历史对话" :disabled="convLoading" @click="refreshConversations"><AppIcon name="refresh" :size="17" /></button>
        </div>
        <nav v-if="!compact" class="cr-history" aria-label="历史对话" :aria-busy="convLoading">
          <p v-if="convError" class="cr-error" role="alert">{{ convError }} <button @click="retryItem ? openConversation(retryItem) : refreshConversations()">重试</button></p>
          <div v-else-if="convLoading && !conversations.length" aria-label="加载中" role="status"><i v-for="n in 3" :key="n" class="cr-skeleton" /></div>
          <p v-else-if="!convGroups.length" role="status">{{ searchTerm ? '已加载的对话中没有匹配项' : '暂无历史对话' }}</p>
          <section v-for="bucket in convGroups" :key="bucket.key">
            <h3>{{ bucket.label }}</h3>
            <div v-for="item in bucket.items" :key="item.conversationId" class="cr-row">
              <button class="cr-item" :disabled="busy" :title="item.title"
                :aria-current="item.conversationId === session.sessionId ? 'page' : undefined" @click="openConversation(item)">
                <AppIcon name="doc" :size="16" /><span>{{ item.title }}</span>
                <time>{{ convTime(item, bucket.key === 'today') }}</time>
              </button>
              <button class="cr-delete" type="button" :aria-label="`删除对话：${item.title}`"
                :title="busy ? '请等待当前任务完成' : '删除对话'" :disabled="busy || !!deleting"
                @click="deleteConversation(item)"><Trash2 :size="15" /></button>
            </div>
          </section>
          <button v-if="conversations.length < convTotal" class="cr-more" :disabled="convLoading" @click="loadMoreConversations">
            {{ convLoading ? '加载中…' : '加载更多对话' }}
          </button>
        </nav>
        <div class="cr-foot">
          <div class="cr-actions">
            <button v-if="visible(manageItems).length" class="cr-manage" aria-label="管理中心" title="管理中心" @click="setZone('manage')">
              <AppIcon name="sliders" :size="18" /><span v-if="!compact">管理中心</span>
            </button>
            <button class="cr-icon" :title="isLight ? '切换深色主题' : '切换浅色主题'" :aria-label="isLight ? '切换深色主题' : '切换浅色主题'" @click="toggleTheme">
              <AppIcon :name="isLight ? 'moon' : 'sun'" :size="18" />
            </button>
          </div>
          <button ref="userChip" class="cr-account" :title="displayName" :aria-label="displayName + '，账号菜单'" aria-haspopup="menu" :aria-expanded="userMenuOpen" @click="toggleUserMenu">
            <span class="cr-avatar">{{ displayName.slice(0,1) }}</span>
            <template v-if="!compact"><span class="cr-profile"><strong>{{ displayName }}</strong><small :title="roleText">{{ roleText }}</small></span><AppIcon name="chevronDown" :size="16" /></template>
          </button>
        </div>
      </aside>
      <aside v-else class="rail m-rail" aria-label="主导航">
        <div class="rail-brand">
          <img src="/ops-logo.png" width="40" height="40" class="brand-logo" alt="" />
          <div class="brand-text">
            <div class="brand-name">智能运维助手</div>
            <div class="brand-sub">Pearl Console</div>
          </div>
        </div>

        <nav ref="navEl" class="rail-nav">
          <span v-show="!!currentItem" ref="thumb" class="nav-thumb" aria-hidden="true" />

          <div v-for="group in groups" :key="group.key" class="nav-group">
            <div v-if="group.label" class="nav-group-title">{{ group.label }}</div>
            <div class="nav-list">
              <router-link
                v-for="item in group.items"
                :key="item.to"
                :to="item.to"
                class="nav-item"
                :class="{ 'is-active': isActive(item) }"
                :aria-current="isActive(item) ? 'page' : undefined"
                @click="onNavItem(item)"
              >
                <AppIcon class="nav-ico" :name="item.icon" :size="16" />
                <span class="nav-label">{{ item.label }}</span>
              </router-link>
            </div>
          </div>

        </nav>

        <div class="rail-foot">
          <button v-if="zone === 'manage' || visible(manageItems).length" type="button" class="zone-toggle"
            :title="zoneAction" :aria-label="zoneAction" @click="setZone(zone === 'workspace' ? 'manage' : 'workspace')">
            <AppIcon :name="zone === 'workspace' ? 'dashboard' : 'chat'" :size="17" />
            <span class="nav-label">{{ zoneAction }}</span>
          </button>
          <button type="button" class="zone-toggle theme-toggle" @click="toggleTheme">
            <AppIcon :name="isLight ? 'moon' : 'sun'" :size="15" />
            <span>{{ isLight ? '深色主题' : '浅色主题' }}</span>
          </button>
          <div class="rail-user">
            <span class="avatar">{{ (auth.me?.displayName || auth.me?.username || '管').slice(0, 1) }}</span>
            <span class="meta">
              <span class="nm">{{ auth.me?.displayName || auth.me?.username || '管理员' }}</span>
              <span class="rl" :title="roleText">{{ roleText }}</span>
            </span>
          </div>
        </div>
      </aside>

      <div v-if="mobile && mobileOpen" class="rail-scrim" aria-hidden="true" @click="mobileOpen = false" />

      <div class="workspace" :inert="isWorkspaceRoute && mobile && mobileOpen">
        <header v-if="!isWorkspaceRoute" class="topbar">
          <button class="icon-btn" type="button" title="切换导航" @click="toggleRail">
            <AppIcon name="dashboard" :size="16" />
          </button>
          <div v-if="!isWorkspaceRoute" class="crumbs" aria-label="当前位置">
            <span v-if="groupLabel">{{ groupLabel }}</span>
            <AppIcon v-if="groupLabel" class="crumb-sep" name="chevronRight" :size="11" />
            <span class="crumb-current">{{ pageTitle }}</span>
          </div>
          <div class="spacer" />
          <button class="icon-btn pearl-theme" type="button" :title="isLight ? '切换深色' : '切换浅色'" @click="toggleTheme">
            <AppIcon :name="isLight ? 'moon' : 'sun'" :size="18" />
          </button>
          <button v-if="!isWorkspaceRoute" type="button" class="cmd-trigger" aria-label="搜索菜单" @click="openPalette">
            <AppIcon name="search" :size="14" />
            <span class="cmd-text">搜索菜单</span>
            <span class="kbd">Ctrl K</span>
          </button>
          <div v-if="!isWorkspaceRoute" class="run-chip" :class="`is-${session.runStatus}`">
            <span class="dot" />
            <span>{{ statusText }}</span>
          </div>
          <button ref="userChip" type="button" class="user-chip" aria-haspopup="menu" :aria-expanded="userMenuOpen" @click="toggleUserMenu">
            <span class="avatar">{{ (auth.me?.displayName || auth.me?.username || '管').slice(0, 1) }}</span>
            <span class="uname">{{ auth.me?.displayName || auth.me?.username || '管理员' }}</span>
            <AppIcon name="chevronDown" :size="12" style="color: var(--txt-3)" />
          </button>
        </header>

        <main ref="contentEl" class="content" tabindex="-1">
          <router-view v-slot="{ Component }">
            <Transition mode="out-in" :css="false" appear @enter="pageEnter" @leave="pageLeave" @after-leave="contentEl?.scrollTo({ top: 0 })">
              <component :is="Component" :key="route.path" />
            </Transition>
          </router-view>
        </main>
      </div>
    </div>

    <GlobalToast />

    <Teleport to="body">
      <Transition :css="false" @enter="(el, done) => overlayEnter(el, done, 'pop')" @leave="(el, done) => overlayLeave(el, done, 'pop')">
        <div v-if="userMenuOpen" ref="userPop" class="menu-pop" role="menu">
          <div class="menu-head">
            <div style="font-weight: 660; font-size: 13px">{{ displayName }}</div>
            <div style="font-size: 11.5px; color: var(--txt-3)">{{ auth.me?.username }}</div>
          </div>
          <button v-if="visible(manageItems).length" class="menu-item" role="menuitem" @click="setZone('manage'); closeUserMenu()">
            <AppIcon name="sliders" :size="15" />管理中心
          </button>
          <button class="menu-item" role="menuitem" @click="openPalette(); closeUserMenu()">
            <AppIcon name="search" :size="15" />搜索菜单
          </button>
          <button class="menu-item is-danger" role="menuitem" @click="logout">
            <AppIcon name="logout" :size="15" />退出登录
          </button>
        </div>
      </Transition>

      <Transition :css="false" @enter="(el, done) => overlayEnter(el, done, 'modal')" @leave="(el, done) => overlayLeave(el, done, 'modal')">
        <div v-if="paletteOpen" class="palette-overlay" @click.self="paletteOpen = false">
          <div class="palette" role="dialog" aria-label="搜索菜单">
            <div class="palette-input">
              <AppIcon name="search" :size="16" style="color: var(--txt-3)" />
              <input
                ref="paletteInput"
                v-model="paletteQuery"
                placeholder="搜索页面、配置项…"
                @keydown="onPaletteKey"
                @input="paletteIndex = 0"
              />
              <span class="kbd">Esc</span>
            </div>
            <div class="palette-list">
              <button
                v-for="(item, i) in paletteItems"
                :key="item.to + item.label"
                class="palette-item"
                :class="{ 'is-active': i === paletteIndex }"
                @mouseenter="paletteIndex = i"
                @click="go(item.to)"
              >
                <AppIcon :name="item.icon" :size="15" />
                <span>{{ item.label }}</span>
                <span class="pi-group">{{ item.to }}</span>
              </button>
              <div v-if="!paletteItems.length" class="palette-empty">没有匹配的页面</div>
            </div>
          </div>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>

<style scoped>
/* 外壳只负责排版；材质、光影、配色全部来自 pearl.css（避免旧样式覆盖黑珍珠） */
.app-frame {
  display: grid;
  height: 100dvh;
  min-height: 0;
}
.zone-toggle {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  width: 100%;
  height: 34px;
  margin-bottom: 8px;
  border-radius: 10px;
  border: 1px solid rgba(187, 188, 203, 0.14);
  background: linear-gradient(150deg, rgba(255, 255, 255, 0.06), rgba(255, 255, 255, 0.015));
  color: var(--txt-2);
  font-size: 12px;
  font-weight: 560;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06);
  transition: color 0.18s ease, border-color 0.18s ease, background 0.18s ease;
}
.app-frame.is-collapsed .rail-foot .zone-toggle {
  width: 42px;
  padding: 0;
  margin-inline: auto;
}
.zone-toggle:hover {
  color: var(--txt);
  border-color: rgba(145, 168, 204, 0.3);
  background: rgba(145, 168, 204, 0.08);
}
.rail-scrim {
  position: fixed;
  inset: 0;
  z-index: 125;
  /* 全屏遮罩不用 backdrop-filter（同 BaseModal），用不透明度压暗 */
  background: rgba(3, 5, 8, 0.72);
}

</style>
<style scoped src="./chat-rail.css"></style>
