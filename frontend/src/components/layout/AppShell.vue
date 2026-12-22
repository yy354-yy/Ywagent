<script setup lang="ts">
/* 黑珍珠外壳：舞台 → 深色外框 → 悬浮导航轨 + 工作区
 * 导航分两域：工作空间（对话）与管理中心（事件/任务/配置）；工单已下线。
 * 菜单可见性仍由后端 /menus/nav 按权限码下发，失败回退全量静态导航。 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppIcon from '@/components/icons/AppIcon.vue'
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
  return codes.join(' · ') || '管理员'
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
  if (userMenuOpen.value) { userMenuOpen.value = false; return }
  userMenuOpen.value = true
  nextTick(() => {
    const rect = userChip.value?.getBoundingClientRect()
    if (rect && userPop.value) {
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

async function newConversation() {
  if (session.runStatus === 'running') return
  session.reset()
  go('/')
  void refreshConversations()
}

/* ---- 历史对话（当前用户，DeepSeek 式侧栏） ------------------------------- */
const conversations = ref<ConversationSummaryDto[]>([])
const convLoading = ref(false)
const convError = ref('')
const convTotal = ref(0)
const CONV_PAGE_SIZE = 10
let convEpoch = 0

async function loadConversations(reset = true) {
  const epoch = ++convEpoch
  convLoading.value = true
  convError.value = ''
  const pageNo = reset ? 1 : Math.floor(conversations.value.length / CONV_PAGE_SIZE) + 1
  try {
    const page = await fetchConversations(pageNo, CONV_PAGE_SIZE)
    if (epoch !== convEpoch) return
    convTotal.value = page.total
    conversations.value = reset ? page.items : [...conversations.value, ...page.items]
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

const convGroups = computed(() => {
  const now = new Date()
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const week = today - 6 * 86_400_000
  const buckets = [
    { key: 'today', label: '今天', items: [] as ConversationSummaryDto[] },
    { key: 'week', label: '最近 7 天', items: [] as ConversationSummaryDto[] },
    { key: 'older', label: '更早', items: [] as ConversationSummaryDto[] },
  ]
  for (const item of conversations.value) {
    const stamp = convStamp(item)
    buckets[stamp >= today ? 0 : stamp >= week ? 1 : 2].items.push(item)
  }
  return buckets.filter((bucket) => bucket.items.length > 0)
})

async function openConversation(item: ConversationSummaryDto) {
  if (session.runStatus === 'running') return
  convError.value = ''
  try {
    const rows = await fetchConversationMessages(item.conversationId, 100)
    session.loadHistory(item.conversationId, [...rows].reverse(), item.title)
    mobileOpen.value = false
    if (route.path !== '/') go('/')
  } catch (err) {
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
const syncMobile = () => { mobile.value = mq.matches; if (!mq.matches) mobileOpen.value = false }

function onGlobalKey(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    if (paletteOpen.value) paletteOpen.value = false
    else openPalette()
  }
  if (e.key === 'Escape') { paletteOpen.value = false; closeUserMenu() }
}

function toggleRail() {
  if (mobile.value) { mobileOpen.value = !mobileOpen.value; return }
  railCollapsed.value = !railCollapsed.value
  localStorage.setItem('ywagent.nav.collapsed', railCollapsed.value ? '1' : '0')
  nextTick(() => syncThumb(true))
}

watch(routePath, () => {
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
  mq.addEventListener('change', syncMobile)
  document.addEventListener('keydown', onGlobalKey)
  installPressFeedback()
  installHoverLift()
  if (frame.value) playShellEntrance(frame.value)
  nextTick(() => syncThumb(true))
  if (!auth.me) void auth.fetchMe()
  void fetchMenuNav()
    .then((rows) => {
      /* “新建对话”没有独立菜单行，始终对登录用户可见；其余按后端权限过滤。 */
      allowedRoutes.value = new Set(['/', ...rows.map((r) => String(r.route))])
      nextTick(() => syncThumb(true))
    })
    .catch(() => { allowedRoutes.value = null })
})
onBeforeUnmount(() => {
  mq.removeEventListener('change', syncMobile)
  document.removeEventListener('keydown', onGlobalKey)
  closeUserMenu()
})
</script>

<template>
  <div class="stage">
    <div ref="frame" class="app-frame" :class="{ 'is-chat': routeName === 'chat', 'is-collapsed': railCollapsed, 'is-mobile-open': mobileOpen }">
      <span class="frame-sheen" aria-hidden="true" />

      <aside class="rail m-rail" aria-label="主导航">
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

          <!-- 工作空间：新建对话下面列出当前用户的历史对话（DeepSeek 式） -->
          <div v-if="zone === 'workspace'" class="conv-block">
            <div class="conv-head">
              <span>历史对话</span>
              <button class="conv-refresh" type="button" title="刷新" :disabled="convLoading" @click="refreshConversations">
                <AppIcon name="refresh" :size="12" />
              </button>
            </div>
            <template v-for="bucket in convGroups" :key="bucket.key">
              <div class="conv-group">{{ bucket.label }}</div>
              <button
                v-for="item in bucket.items"
                :key="item.conversationId"
                type="button"
                class="conv-item"
                :class="{ 'is-active': item.conversationId === session.sessionId }"
                :title="item.title || '新会话'"
                @click="openConversation(item)"
              >
                <span class="conv-title">{{ item.title || '新会话' }}</span>
              </button>
            </template>
            <p v-if="convError" class="conv-note is-error">{{ convError }}</p>
            <p v-else-if="convLoading && !conversations.length" class="conv-note">正在加载…</p>
            <p v-else-if="!conversations.length" class="conv-note">还没有历史对话</p>
            <button
              v-if="conversations.length < convTotal"
              class="conv-more"
              type="button"
              :disabled="convLoading"
              @click="loadMoreConversations"
            >
              {{ convLoading ? '加载中…' : `加载更多（还有 ${convTotal - conversations.length} 条）` }}
            </button>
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

      <div class="workspace">
        <header class="topbar">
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
            <div style="font-weight: 660; font-size: 13px">{{ auth.me?.displayName || '管理员' }}</div>
            <div style="font-size: 11.5px; color: var(--txt-3)">@{{ auth.me?.username || 'admin' }}</div>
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

/* ---- 历史对话侧栏（DeepSeek 式） ---- */
.conv-block {
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin: 10px 6px 6px;
  padding-top: 10px;
  border-top: 1px solid rgba(187, 188, 203, 0.08);
}
.conv-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 8px 4px;
  font-size: 10.5px;
  letter-spacing: 0.04em;
  color: var(--txt-3);
}
.conv-refresh {
  width: 20px;
  height: 20px;
  display: grid;
  place-items: center;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--txt-3);
}
.conv-refresh:hover:not(:disabled) {
  color: var(--txt-2);
  border-color: rgba(187, 188, 203, 0.16);
  background: rgba(255, 255, 255, 0.04);
}
.conv-refresh:disabled { opacity: 0.5; }
.conv-group {
  padding: 9px 8px 3px;
  font-size: 9.5px;
  letter-spacing: 0.08em;
  color: var(--txt-3);
  opacity: 0.85;
}
.conv-item {
  width: 100%;
  padding: 7px 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  text-align: left;
  transition: background 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}
.conv-title {
  display: block;
  font-size: 12px;
  line-height: 1.45;
  color: var(--txt-2);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.conv-item:hover {
  background: rgba(255, 255, 255, 0.04);
  border-color: rgba(187, 188, 203, 0.1);
}
.conv-item:hover .conv-title { color: var(--txt); }
.conv-item.is-active {
  background: rgba(145, 168, 204, 0.1);
  border-color: rgba(145, 168, 204, 0.2);
}
.conv-item.is-active .conv-title { color: var(--txt); }
.conv-note {
  margin: 4px 8px 0;
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--txt-3);
}
.conv-note.is-error { color: var(--sev); }
.conv-more {
  margin: 6px 6px 2px;
  padding: 6px 8px;
  border: 1px solid rgba(187, 188, 203, 0.1);
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.02);
  color: var(--txt-3);
  font-size: 10.5px;
  transition: color 0.16s ease, border-color 0.16s ease, background 0.16s ease;
}
.conv-more:hover:not(:disabled) {
  color: var(--txt-2);
  border-color: rgba(187, 188, 203, 0.2);
  background: rgba(255, 255, 255, 0.04);
}
.conv-more:disabled { opacity: 0.6; }
/* 折叠后只留图标，历史对话隐藏 */
.app-frame.is-collapsed .conv-block { display: none; }
</style>
