<script setup lang="ts">
/* 黑珍珠外壳：舞台 → 深色外框 → 悬浮导航轨 + 工作区
 * 导航分两域：工作空间（对话/事件/工单/任务）与管理中心（系统/通用/业务配置）
 * 菜单可见性仍由后端 /menus/nav 按权限码下发，失败回退全量静态导航。 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppIcon from '@/components/icons/AppIcon.vue'
import { fetchMenuNav } from '@/api/endpoints'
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

const STORE_KEY = 'ywagent.nav.zone'

/* 工作空间只放“新建对话”；历史会话作为留存日志放进管理中心（系统管理）。 */
const workspace: NavItem[] = [
  { label: '新建对话', to: '/', icon: 'plus', routes: ['chat'] },
]

const runtimeItems: NavItem[] = [
  { label: '事件中心', to: '/incidents', icon: 'alert', routes: ['incident-list', 'incident-detail'] },
  { label: '工单列表', to: '/tickets', icon: 'send', routes: ['tickets'] },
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
  { label: '数据库管理', to: '/datasources', icon: 'server', routes: ['datasources'] },
  { label: '探针管理', to: '/probes', icon: 'probe', routes: ['probes'] },
  { label: '资产管理', to: '/assets', icon: 'node', routes: ['assets'] },
  { label: '图谱管理', to: '/graph-config', icon: 'topo', routes: ['graph-config'] },
  { label: '容器管理', to: '/containers', icon: 'box', routes: ['containers'] },
  { label: '接口管理', to: '/interfaces', icon: 'key', routes: ['interfaces'] },
]
const businessItems: NavItem[] = [
  { label: '规则构建', to: '/rules', icon: 'git', routes: ['rules'] },
  { label: '图谱构建', to: '/topology', icon: 'topo', routes: ['topology'] },
  { label: '服务授权', to: '/service-authorization', icon: 'shield', routes: ['service-authorization'] },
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
const zone = ref<Zone>(isWorkspaceRoute.value ? 'workspace' : 'manage')

const allowedRoutes = ref<Set<string> | null>(null)
function visible(items: NavItem[]): NavItem[] {
  if (!allowedRoutes.value) return items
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
    { key: 'data', label: '数据与资产', items: visible(dataItems) },
    { key: 'business', label: '业务配置', items: visible(businessItems) },
    { key: 'system', label: '系统管理', items: visible(systemItems) },
  ].filter((g) => g.items.length > 0)
})

const currentItem = computed(() =>
  allItems.find((item) => item.to === routePath.value || item.routes.includes(routeName.value)),
)
const pageTitle = computed(() => currentItem.value?.label ?? (route.meta.title as string | undefined) ?? '智能运维助手')
const groupLabel = computed(() => (zone.value === 'manage' ? '管理中心' : '工作空间'))
const statusText = computed(() => ({
  idle: '空闲',
  running: '分析中',
  completed: '已完成',
  failed: '失败',
  canceled: '已取消',
}[session.runStatus]))
const isActive = (item: NavItem) => item.routes.includes(routeName.value)

function syncThumb(instant = false) {
  const target = navEl.value?.querySelector<HTMLElement>('.nav-item.is-active') ?? null
  if (thumb.value) thumb.value.style.opacity = target ? '1' : '0'
  slideThumb(thumb.value, target, 'y', instant)
}

function setZone(next: Zone) {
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
async function newConversation() {
  /* 已在对话页时 router.push('/') 会被去重，必须显式清空当前会话；
   * 不在对话页则由路由重新挂载 ChatView（本身就是新会话）。 */
  go('/')
  if (isWorkspaceRoute.value) {
    window.dispatchEvent(new CustomEvent('ywagent:new-session'))
  }
}

/** 导航点击：工作空间的“新建对话”需要额外触发新会话。 */
function onNavClick(item: NavItem) {
  mobileOpen.value = false
  if (item.to === '/') newConversation()
}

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
    <div ref="frame" class="app-frame" :class="{ 'is-collapsed': railCollapsed, 'is-mobile-open': mobileOpen }">
      <span class="frame-sheen" aria-hidden="true" />

      <aside class="rail m-rail" aria-label="主导航">
        <div class="rail-brand">
          <span class="brand-mark" aria-hidden="true"><span class="brand-dot" /></span>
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
                @click="onNavClick(item)"
              >
                <AppIcon class="nav-ico" :name="item.icon" :size="16" />
                <span class="nav-label">{{ item.label }}</span>
              </router-link>
            </div>
          </div>
        </nav>

        <div class="rail-foot">
          <button type="button" class="zone-toggle" @click="setZone(zone === 'workspace' ? 'manage' : 'workspace')">
            <AppIcon :name="zone === 'workspace' ? 'dashboard' : 'plus'" :size="16" />
            <span>{{ zone === 'workspace' ? '管理中心' : '返回对话' }}</span>
          </button>
          <div class="rail-user">
            <span class="avatar">{{ (auth.me?.displayName || auth.me?.username || '管').slice(0, 1) }}</span>
            <span class="meta">
              <span class="nm">{{ auth.me?.displayName || auth.me?.username || '管理员' }}</span>
              <span class="rl">{{ (auth.me?.roles || ['ADMIN']).join(' · ') }}</span>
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
          <button type="button" class="cmd-trigger" aria-label="搜索菜单" @click="openPalette">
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
          <button class="menu-item" role="menuitem" @click="setZone('manage'); closeUserMenu()">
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
.zone-toggle:hover {
  color: var(--txt);
  border-color: rgba(145, 168, 204, 0.3);
  background: rgba(145, 168, 204, 0.08);
}
.rail-scrim {
  position: fixed;
  inset: 0;
  z-index: 125;
  /* 移动端导航遮罩同样不用 backdrop-filter，避免整屏闪屏 */
  background: rgba(3, 5, 8, 0.64);
}
</style>