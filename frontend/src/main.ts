import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import { isLight } from './composables/usePearlTheme'
import { router } from './router'
import './styles/theme.css'
import './styles/theme-light.css'
import './styles/pearl.css'
import './styles/workspace.css'
import './styles/pearl-next.css'
import './styles/controls.css'
import './styles/chat-tokens.css'

/* 主题切换（深/浅）：持久化于 localStorage('ywagent.theme')，默认浅色。
 * 浅色以 body.ui-light 作用域覆盖同一套 token，无需重载页面。
 * URL 预览钩子：?theme=light|dark 覆盖本次（截图/分享用），?token= 注入登录态。 */
{
  const qp = new URLSearchParams(window.location.search)
  const themeParam = qp.get('theme')
  if (themeParam === 'light' || themeParam === 'dark') {
    localStorage.setItem('ywagent.theme', themeParam)
    qp.delete('theme')
    const qs = qp.toString()
    window.history.replaceState(null, '', `${window.location.pathname}${qs ? '?' + qs : ''}`)
  }
}
isLight.value = localStorage.getItem('ywagent.theme') !== 'dark'
if (isLight.value) {
  document.body.classList.add('ui-light')
}

const app = createApp(App).use(createPinia()).use(router)
void router.isReady().then(() => app.mount('#app'))
