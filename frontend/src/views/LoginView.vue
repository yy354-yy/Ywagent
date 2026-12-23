<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import AppIcon from '@/components/icons/AppIcon.vue'
import { EASE, gsap, motionSkipped } from '@/composables/motion'
import { consumeSessionExpired, getToken, request } from '@/api/client'
import { isLight, toggleTheme } from '@/composables/usePearlTheme'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const username = ref('admin')
const password = ref('Admin@12345')
const error = ref('')
const useMock = (import.meta.env.VITE_USE_MOCK ?? 'false').toLowerCase() === 'true'

const card = ref<HTMLElement | null>(null)
const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
const now = ref(new Date())
const dateFormat = new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric' })
const weekday = new Intl.DateTimeFormat('zh-CN', { weekday: 'long' })
let timer: number

const showPassword = ref(false)
const health = ref<{ ok: boolean; latency: number | null } | null>(null)

async function probeHealth() {
  const start = performance.now()
  try {
    const res = await request<{ status: string }>('/healthz', { envelope: false })
    health.value = { ok: res.status === 'ok', latency: Math.round(performance.now() - start) }
  } catch {
    health.value = { ok: false, latency: null }
  }
}

/* ── 登录成功：按钮收拢为圆 → 对勾描出 → 进入外壳 ── */
const succeeded = ref(false)
const submitting = ref(false)

async function submit(): Promise<void> {
  if (submitting.value) return
  error.value = ''
  submitting.value = true
  try {
    await auth.login(username.value.trim(), password.value)
    succeeded.value = true
    const orb = card.value?.querySelector<HTMLElement>('.success-orb')
    if (orb && !motionSkipped()) {
      const ring = orb.querySelector<SVGCircleElement>('circle')
      const check = orb.querySelector<SVGPathElement>('path')
      await new Promise<void>((resolve) => {
        const tl = gsap.timeline({ onComplete: resolve })
        tl.fromTo(orb, { width: orb.parentElement!.clientWidth }, { width: 46, duration: 0.36, ease: EASE.swap })
        if (ring) tl.fromTo(ring, { strokeDashoffset: 126 }, { strokeDashoffset: 0, duration: 0.46, ease: EASE.reveal }, '-=0.08')
        if (check) tl.fromTo(check, { strokeDashoffset: 24 }, { strokeDashoffset: 0, duration: 0.3, ease: EASE.settle }, '-=0.2')
      })
    }
    const redirect = typeof route.query.redirect === 'string' && route.query.redirect.startsWith('/') ? route.query.redirect : '/'
    await router.replace(redirect)
  } catch (e) {
    succeeded.value = false
    error.value = e instanceof Error ? e.message : '登录失败，请稍后重试'
  } finally {
    submitting.value = false
  }
}

onMounted(() => {
  if (getToken()) { void router.replace('/'); return }
  if (consumeSessionExpired()) error.value = '登录已过期，请重新登录'
  void probeHealth()
  timer = window.setInterval(() => { now.value = new Date() }, 1000)
})
onUnmounted(() => window.clearInterval(timer))
</script>

<template>
  <main class="login" :class="{ 'is-light': isLight }">
    <div class="scene-background" aria-hidden="true">
      <video :key="String(isLight)" :autoplay="!reduceMotion" class="canvas-video"
        :src="isLight ? '/media/server-light-1080p.mp4' : '/media/server-dark-1080p.mp4'"
        muted loop playsinline preload="auto" />
    </div>
    <div class="scene-actions">
      <button type="button" :title="isLight ? '切换深色主题' : '切换浅色主题'" @click="toggleTheme">
        <AppIcon :name="isLight ? 'moon' : 'sun'" :size="19" />
      </button>
    </div>

    <div class="access-group">
      <time class="scene-clock" :datetime="now.toISOString()">
        <span class="clock-main">{{ now.toTimeString().slice(0, 5) }}</span>
        <span class="clock-seconds">
          <svg viewBox="0 0 64 64" aria-hidden="true">
            <path v-for="n in 60" :key="n"
              :transform="'rotate(' + (n - 1) * 6 + ' 32 32)'"
              :d="n % 5 === 1 ? 'M32 2v7' : 'M32 2v4'"
              :class="{ elapsed: n <= now.getSeconds(), current: n === now.getSeconds() + 1 }" />
          </svg>
          {{ now.toTimeString().slice(6, 8) }}
        </span>
        <span class="clock-date">
          <strong>{{ dateFormat.format(now) }}</strong>
          {{ weekday.format(now) }}
        </span>
      </time>
      <header class="identity">
        <img src="/login-infinity.svg" alt="" width="56" height="40" />
        <div>
          <h1 id="product-name">智能运维助手</h1>
          <span>告警研判 · 知识检索 · 根因分析</span>
        </div>
      </header>
      <section ref="card" class="access-panel" aria-labelledby="login-heading">
        <h2 id="login-heading">账号登录</h2>
        <form class="login-form" novalidate @submit.prevent="submit">
          <label class="field">
            <span class="field-label">账号</span>
            <span class="credential">
              <AppIcon name="user" :size="15" />
              <input v-model="username" autocomplete="username" placeholder="请输入账号" />
            </span>
          </label>
          <div class="field">
            <label for="login-password" class="field-label">密码</label>
            <span class="credential">
              <AppIcon name="lock" :size="15" />
              <input id="login-password" v-model="password" :type="showPassword ? 'text' : 'password'" autocomplete="current-password" placeholder="请输入密码" />
              <button type="button" class="reveal-password" :aria-pressed="showPassword"
                :title="showPassword ? '隐藏密码' : '显示密码'" @click="showPassword = !showPassword">
                <AppIcon name="eye" :size="18" />
              </button>
            </span>
          </div>

          <p v-if="error" class="login-error" role="alert">
            <AppIcon name="alert" :size="14" />{{ error }}
          </p>

          <div class="login-submit-slot">
            <button v-if="!succeeded" type="submit" class="login-submit" :disabled="submitting">
              <span v-if="submitting" class="spinner" aria-hidden="true" />
              <span>{{ submitting ? '正在登录…' : '登录工作台' }}</span>
              <AppIcon v-if="!submitting" name="chevronRight" :size="14" />
            </button>
            <div v-else class="success-orb" role="status" aria-label="登录成功，正在进入">
              <svg width="30" height="30" viewBox="0 0 46 46" aria-hidden="true">
                <circle cx="23" cy="23" r="20" stroke-dasharray="126" fill="none" />
                <path d="m15 23.5 5.5 5.5L31.5 18" stroke-dasharray="24" fill="none" />
              </svg>
            </div>
          </div>
        </form>
      </section>
      <footer class="scene-info">
        <p v-if="useMock" class="demo-note">演示模式 · 输入任意非空账号即可进入</p>
        <div v-else class="connection" role="status">
          <i :class="{ online: health?.ok, offline: health && !health.ok }" />
          <span>{{ !health ? '正在连接服务' : health.ok ? '服务运行正常' : health.latency === null ? '服务连接失败' : '服务状态异常' }}</span>
          <span v-if="health?.latency != null">{{ health.latency }} ms</span>
        </div>
      </footer>
    </div>
  </main>
</template>

<style scoped>
.login {
  --scene-unit: clamp(16px, 12px + .25vw, 17.6px);
  --base: var(--sky);
  --ink: var(--txt);
  --clock-start: #d7efff;
  --clock-mid: #87caff;
  --clock-end: #56e1ee;
  --clock-halo: #48baff25;
  --sub: #c1d4eb;
  --edge: #b3d9ff38;
  --field: #091c34a6;
  --glass: linear-gradient(145deg, #1e3a57d9, #12263dbd);
  --highlight: #d9f5ff24;
  --focus: #56bced;
  --action: var(--brand-blue);
  --led: #52dfbc;
  position: relative;
  isolation: isolate;
  height: 100dvh;
  overflow: hidden auto;
  display: flex;
  flex-direction: column;
  padding: 28px 0;
  background: var(--base);
  color: var(--ink);
  transition: background-color .25s, color .25s;
}
.login.is-light {
  --clock-start: #18447f;
  --clock-mid: #1269bc;
  --clock-end: #007e97;
  --clock-halo: #3baff51c;
  --sub: #415b74;
  --edge: #c3cfdd;
  --field: #ffffffbd;
  --glass: linear-gradient(145deg, #ffffffd1, #e8f0fa85);
  --highlight: #fffffff2;
  --focus: #348dc5;
  --led: #09866d;
}
.scene-background { position: fixed; inset: 0; z-index: -1; overflow: clip; pointer-events: none; }
.canvas-video {
  position: absolute;
  top: 0;
  /* 以机柜右缘为缩放锚点，保留视频中的虚化区域。 */
  width: max(100%, calc(147 * var(--scene-unit)), 177.78dvh);
  left: 42%;
  transform: translateX(-42%);
  height: 100%;
  object-fit: cover;
}
.scene-actions { position: absolute; right: 3vw; top: 3.6vh; display: flex; gap: 10px; }
.scene-actions button, .reveal-password {
  display: grid; place-items: center; width: 38px; height: 38px;
  background: transparent; border: none; border-radius: 50%; color: var(--sub); cursor: pointer;
}
.scene-actions button { background: var(--glass); border: 1px solid var(--highlight); }
.scene-actions button:hover, .reveal-password:hover { color: var(--ink); background: var(--field); }
.access-group {
  flex: none;
  font-size: var(--scene-unit);
  width: 26em;
  margin: auto max(4vw, calc(28vw - 13em)) auto auto;
}
.identity { display: flex; align-items: center; gap: 16px; margin: 0 1em 1.85em; }
.identity img { width: 56px; height: auto; filter: drop-shadow(0 3px 4px #153f6726); }
.identity h1 { margin: 0; color: var(--ink); font: 600 1.8em/1.3 var(--font-ui); letter-spacing: .02em; }
.identity span { display: block; margin-top: 6px; font-size: 14px; letter-spacing: .04em; color: var(--sub); }
.access-panel {
  margin: 0 .5em;
  padding: 2em;
  background: var(--glass);
  border: 1px solid var(--highlight);
  border-radius: 24px;
  box-shadow: 0 2px 6px #1f365808, 0 16px 48px #1f365814, inset 0 1px var(--highlight);
}
.access-panel h2 { margin: 0 0 1em; font: 600 1.36em/1.4 var(--font-ui); color: var(--ink); }
.login-form, .field { display: grid; grid-template-columns: minmax(0, 1fr); gap: 19px; }
.field { gap: 8px; }
.field-label { font-size: 14px; font-weight: 500; }
.credential {
  display: flex; align-items: center; gap: 11px; min-width: 0;
  height: clamp(48px, 3em, 52px); padding: 0 6px 0 15px;
  border-radius: 11px; border: 1px solid var(--edge);
  background: var(--field); color: var(--sub);
  transition: background-color .25s, border-color .2s, box-shadow .2s;
}
.credential:focus-within { border-color: var(--focus); box-shadow: 0 0 0 3px #56bced24; }
.login .credential input {
  flex: 1; min-width: 0; height: 100%; padding: 0; background: transparent;
  border: none; outline: none; box-shadow: none; color: var(--ink); font-size: 15px;
}
.credential input::placeholder { color: var(--sub); }
.reveal-password[aria-pressed=true] { color: var(--focus); }
.login-error { display: flex; gap: 8px; align-items: center; font-size: 14px; color: var(--sev); }
.login-submit-slot { display: flex; justify-content: center; margin-top: 6px; }
.login .login-submit {
  width: 100%; height: 50px; border: 1px solid #ffffff29; border-radius: 11px;
  display: flex; align-items: center; justify-content: center; gap: 10px;
  font-size: 16px; font-weight: 600; cursor: pointer; color: white;
  background: var(--primary);
  box-shadow: 0 6px 16px #134a8126, inset 0 1px #ffffff29;
  transition: filter .2s, box-shadow .2s;
}
.login .login-submit:hover:not(:disabled) { filter: brightness(1.07); box-shadow: 0 7px 19px #134a8136; }
.login-submit:disabled { opacity: .75; cursor: wait; }
.spinner { width: 15px; height: 15px; border: 2px solid white; border-right-color: transparent; border-radius: 50%; animation: spin .7s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.success-orb { height: 50px; display: grid; place-items: center; color: var(--ok); }
.success-orb svg { stroke: currentColor; stroke-width: 2.4; stroke-linecap: round; stroke-linejoin: round; }
.scene-info, .connection {
  display: flex; align-items: center; gap: 8px; font-variant-numeric: tabular-nums;
}
.scene-info { justify-content: center; margin: 22px 1.4em 0; color: var(--sub); font-size: 13px; }
.scene-clock {
  display: flex;
  align-items: center;
  margin: 0 1em clamp(26px, 5vh, 60px);
  gap: 1.1em;
  color: var(--ink);
  font-variant-numeric: tabular-nums;
}
.clock-main {
  font: 400 4.55em/1 'Segoe UI', system-ui, sans-serif;
  font-variant-numeric: tabular-nums;
  letter-spacing: -.045em;
  color: var(--clock-start);
  padding-right: .055em;
}
@supports (background-clip: text) {
  .clock-main {
    background: linear-gradient(110deg, var(--clock-start) 5%, var(--clock-mid) 58%, var(--clock-end));
    background-clip: text;
    color: transparent;
  }
}
@media (forced-colors: active) {
  .clock-main { color: CanvasText; background: none; }
}
.clock-seconds {
  position: relative;
  display: grid;
  place-items: center;
  width: 3.15em;
  aspect-ratio: 1;
  border-radius: 50%;
  background: radial-gradient(circle, var(--clock-halo), transparent 72%);
  color: var(--clock-mid);
  font: 500 1.16em/1 var(--font-mono);
}

.clock-seconds svg { position: absolute; inset: 0; width: 100%; stroke: currentColor; stroke-width: 1.45; }
.clock-seconds path { opacity: .22; }
.clock-seconds .elapsed { opacity: 1; stroke: var(--clock-mid); }
.clock-seconds .current {
  opacity: 1;
  stroke: var(--clock-end);
  stroke-width: 3;
  stroke-linecap: round;
  filter: drop-shadow(0 0 2px var(--focus));
}
.clock-date {
  display: grid;
  gap: 5px;
  margin-left: auto;
  text-align: right;
  color: var(--clock-end);
  font-size: .94em;
  white-space: nowrap;
}
.clock-date strong { font-size: 1.19em; font-weight: 550; color: var(--clock-start); }
.connection i { background: currentColor; width: 7px; height: 7px; border-radius: 50%; }
.connection .online { background: var(--led); }
.connection .offline { background: var(--sev); }
@media(prefers-reduced-motion: no-preference) {
  .canvas-video { animation: appear .25s ease-out; }
  .identity { animation: appear .45s ease-out; }
  .access-panel { animation: enter .48s ease-out; }
  .connection .online { animation: breathe 3.5s ease-in-out infinite; }

}
@keyframes appear { from { opacity: 0; } }
@keyframes enter { from { opacity: 0; transform: translateY(12px); } }
@keyframes breathe { 50% { box-shadow: 0 0 0 4px color-mix(in srgb,var(--led) 15%,transparent); } }
@media(max-width: 920px) {
  .login { padding: 80px 0 32px; }
  .scene-background::after { content: ''; position: absolute; inset: 0; background: linear-gradient(90deg, transparent, var(--base) 65%); opacity: .68; }
  .canvas-video { width: 100%; left: 0; transform: none; object-position: 56% center; }
  .access-group { margin: auto; width: min(26em, 100% - 32px); }
  .access-panel { padding: 26px 22px; margin: 0; }
  .identity { margin: 0 0 26px; justify-content: center; }
  .identity h1 { font-size: 26px; }
  .scene-info { margin-inline: 4px; flex-wrap: wrap; }
  .scene-clock { margin-inline: 4px; gap: 12px; font-size: clamp(12px, 3.65vw, 16px); }
}
@media(max-width: 380px) {
  .scene-info { flex-direction: column; }
  .identity { gap: 10px; }
  .identity span { letter-spacing: 0; font-size: 13px; }
}
@media(max-height: 800px) {
  .scene-clock { margin-bottom: 20px; }
  .clock-main { font-size: 3.65em; }
  .clock-seconds { font-size: 1em; }
  .identity { margin-bottom: 20px; }
}
@media(max-height: 710px) {
  .login { padding-block: 62px 16px; }
  .access-panel { padding-block: 20px; }
  .scene-actions { top: 16px; }
}
</style>
