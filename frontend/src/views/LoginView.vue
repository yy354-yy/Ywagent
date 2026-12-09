<script setup lang="ts">
/* 登录页（黑珍珠）：左画布实时仪表 + 右玻璃登录卡
 * 全部状态来自真实接口：/healthz 延迟、本机时钟、登录错误；不展示虚构指标。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import AppIcon from '@/components/icons/AppIcon.vue'
import Odometer from '@/components/instruments/Odometer.vue'
import { EASE, afterTwoFrames, gsap, motionSkipped, trackGlow } from '@/composables/motion'
import { getToken, request } from '@/api/client'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const username = ref('admin')
const password = ref('Admin@12345')
const error = ref('')
const useMock = (import.meta.env.VITE_USE_MOCK ?? 'false').toLowerCase() === 'true'

const root = ref<HTMLElement | null>(null)
const card = ref<HTMLElement | null>(null)

/* ── 左侧仪表：真实时钟 + 服务健康 ── */
const now = ref(new Date())
const health = ref<{ ok: boolean; latency: number | null }>({ ok: false, latency: null })
const clock = computed(() => now.value.toTimeString().slice(0, 8))
const dateLine = computed(() => {
  const d = now.value
  return `${d.getFullYear()}.${String(d.getMonth() + 1).padStart(2, '0')}.${String(d.getDate()).padStart(2, '0')}`
})
const TICKS = Array.from({ length: 60 }, (_, i) => {
  const a = (i / 60) * Math.PI * 2 - Math.PI / 2
  const major = i % 5 === 0
  return {
    i,
    x1: 50 + Math.cos(a) * (major ? 39 : 42),
    y1: 50 + Math.sin(a) * (major ? 39 : 42),
    x2: 50 + Math.cos(a) * 47,
    y2: 50 + Math.sin(a) * 47,
    major,
  }
})
let clockTimer = 0

async function probeHealth() {
  backgroundHealth()
}

async function backgroundHealth() {
  const start = performance.now()
  try {
    const res = await request<{ status: string }>('/healthz', { envelope: false })
    health.value = { ok: res.status === 'ok', latency: Math.round(performance.now() - start) }
  } catch {
    health.value = { ok: false, latency: null }
  }
}

/* ── 登录卡随指针轻倾（≤4°） ── */
let tiltX: ((v: number) => void) | null = null
let tiltY: ((v: number) => void) | null = null
function onTilt(event: PointerEvent) {
  if (!card.value || !tiltX || !tiltY || motionSkipped()) return
  const r = card.value.getBoundingClientRect()
  const px = (event.clientX - r.left) / r.width - 0.5
  const py = (event.clientY - r.top) / r.height - 0.5
  tiltY(Math.max(-1, Math.min(1, px * 2)) * 4)
  tiltX(Math.max(-1, Math.min(1, py * 2)) * -3)
}
function resetTilt() { tiltX?.(0); tiltY?.(0) }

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

/* ── 开场编排：品牌 → 标题 → 刻度 → 登录卡；本次会话只播一次 ── */
const INTRO_KEY = 'ywagent.login-intro'
let intro: gsap.core.Timeline | null = null
let introGuard = 0
const fastForward = () => intro?.timeScale(6)

function playIntro() {
  const el = root.value
  if (!el) return
  let seen = false
  try { seen = sessionStorage.getItem(INTRO_KEY) === '1' } catch { /* 忽略 */ }
  if (motionSkipped()) { el.classList.add('is-entrance-ready'); return }
  const q = (s: string) => el.querySelectorAll(s)
  const ITEMS = '.login-brand, .hero-line, .cap-item, .login-card, .login-plate'
  /* 兜底：入场动画把元素设成 opacity:0，任何异常（后台标签页里 rAF 不触发、
   * 合成器丢帧、timeline 被打断）都不允许内容停在不可见状态。 */
  const revealNow = () => {
    el.classList.add('is-entrance-ready')
    gsap.set(q(ITEMS), { opacity: 1, y: 0, clearProps: 'transform' })
  }
  intro = gsap.timeline({ paused: true, onComplete: () => { window.clearTimeout(introGuard); intro = null } })
  intro.set([...q(ITEMS)], { opacity: 0, y: 16 })
  intro.add(() => el.classList.add('is-entrance-ready'))
  intro.to(q('.login-brand'), { opacity: 1, y: 0, duration: 0.7, ease: EASE.reveal }, 0)
  intro.to(q('.hero-line'), { opacity: 1, y: 0, duration: 0.9, ease: EASE.reveal, stagger: 0.08 }, 0.1)
  intro.to(q('.login-plate'), { opacity: 1, y: 0, duration: 0.7, ease: EASE.reveal, stagger: 0.08 }, 0.34)
  intro.to(q('.cap-item'), { opacity: 1, y: 0, duration: 0.65, ease: EASE.reveal, stagger: 0.06 }, 0.4)
  intro.to(q('.login-card'), { opacity: 1, y: 0, duration: 0.8, ease: EASE.glide }, 0.2)
  intro.add(() => { gsap.set(q('.login-brand, .hero-line, .cap-item, .login-plate'), { clearProps: 'transform' }) })
  if (seen) intro.timeScale(2.4)
  try { sessionStorage.setItem(INTRO_KEY, '1') } catch { /* 忽略 */ }
  afterTwoFrames(() => intro?.play(0))
  introGuard = window.setTimeout(() => {
    if (!intro || intro.progress() >= 1) return
    intro.kill()
    intro = null
    revealNow()
  }, 4000)
}

const CAPABILITIES = [
  { icon: 'chat', title: '对话与检索', desc: '知识库、图谱与数据库只读工具按问题自动选择' },
  { icon: 'activity', title: '根因分析', desc: '事实卡、证据支持与缺失清单来自真实分析运行' },
  { icon: 'alert', title: '事件与工单', desc: '告警归并、恢复确认与外部工单状态对账' },
  { icon: 'shield', title: '权限与审计', desc: '菜单、按钮、服务授权同源，关键动作全量留痕' },
]

onMounted(() => {
  // 已登录时直接进入，不再展示登录页
  if (getToken()) { void router.replace('/'); return }
  probeHealth()
  clockTimer = window.setInterval(() => { if (!document.hidden) now.value = new Date() }, 1000)
  if (card.value && window.matchMedia('(hover: hover)').matches) {
    tiltX = gsap.quickTo(card.value, 'rotationX', { duration: 0.6, ease: 'power3.out' })
    tiltY = gsap.quickTo(card.value, 'rotationY', { duration: 0.6, ease: 'power3.out' })
  }
  playIntro()
  window.addEventListener('pointerdown', fastForward, { once: true })
  window.addEventListener('keydown', fastForward, { once: true })
})
onBeforeUnmount(() => {
  window.clearInterval(clockTimer)
  window.clearTimeout(introGuard)
  window.removeEventListener('pointerdown', fastForward)
  window.removeEventListener('keydown', fastForward)
  intro?.kill()
})
</script>

<template>
  <div ref="root" class="login">
    <section class="login-canvas" aria-label="系统介绍">
      <div class="canvas-grid" aria-hidden="true" />

      <div class="login-brand">
        <span class="brand-mark"><span class="brand-dot" /></span>
        <div>
          <div class="brand-name">智能运维助手</div>
          <div class="brand-sub">PEARL CONSOLE · 内网部署</div>
        </div>
      </div>

      <div class="canvas-main">
        <div class="canvas-copy">
          <span class="eyebrow hero-line">统一对话入口 · 运维工作台</span>
          <h1 class="login-title">
            <span class="hero-line">把告警、知识、证据</span>
            <span class="hero-line">收进同一条分析链。</span>
          </h1>
          <p class="login-lead hero-line">
            对话自动检索知识库、查询图谱与只读数据库；事实、引用与运行过程都来自真实接口，不做展示性推断。
          </p>
        </div>

        <div class="login-plate is-dial" aria-hidden="true">
          <svg viewBox="0 0 100 100">
            <line
              v-for="t in TICKS"
              :key="t.i"
              :class="['dial-tick', { 'is-major': t.major, 'is-on': t.i <= now.getSeconds() }]"
              :x1="t.x1" :y1="t.y1" :x2="t.x2" :y2="t.y2"
            />
          </svg>
          <div class="dial-center">
            <span class="dial-time tnum">{{ clock }}</span>
            <span class="dial-date">{{ dateLine }}</span>
          </div>
        </div>
      </div>

      <div class="canvas-plates">
        <div class="login-plate is-health">
          <span class="eyebrow">服务状态</span>
          <span :class="['health-dot', { 'is-ok': health.ok }]" aria-hidden="true" />
          <b>{{ health.ok ? '运行正常' : health.latency === null ? '连接中断' : '状态异常' }}</b>
          <span class="plate-sub">
            <Odometer :value="health.latency" /><span class="unit">ms</span>
          </span>
        </div>

        <ul class="login-plate cap-list">
          <li v-for="cap in CAPABILITIES" :key="cap.title" class="cap-item">
            <span class="cap-ico"><AppIcon :name="cap.icon" :size="15" /></span>
            <span class="cap-body">
              <span class="cap-title">{{ cap.title }}</span>
              <span class="cap-desc">{{ cap.desc }}</span>
            </span>
          </li>
        </ul>
      </div>

      <div class="login-foot">仅限授权账号访问 · 所有操作写入审计</div>
    </section>

    <section class="login-side" @pointermove="onTilt" @pointerleave="resetTilt">
      <div ref="card" class="login-card m-float m-glow" role="region" aria-labelledby="login-heading" @pointermove="trackGlow">
        <span class="glow-layer" aria-hidden="true" />
        <div class="login-card-inner">
          <span class="eyebrow">账号登录</span>
          <h2 id="login-heading" class="login-card-title">进入工作台</h2>
          <p class="login-card-sub">使用平台账号登录，权限由后端实时校验</p>

          <form class="login-form" novalidate @submit.prevent="submit">
            <label class="field">
              <span class="field-label">账号</span>
              <span class="input-shell">
                <AppIcon name="user" :size="15" />
                <input v-model="username" autocomplete="username" placeholder="请输入账号" />
              </span>
            </label>
            <label class="field">
              <span class="field-label">密码</span>
              <span class="input-shell">
                <AppIcon name="lock" :size="15" />
                <input v-model="password" type="password" autocomplete="current-password" placeholder="请输入密码" />
              </span>
            </label>

            <p v-if="error" class="login-error" role="alert">
              <AppIcon name="alert" :size="14" />{{ error }}
            </p>

            <div class="login-submit-slot">
              <button v-if="!succeeded" type="submit" class="login-submit" :disabled="submitting">
                <span v-if="submitting" class="spinner" aria-hidden="true" />
                <span>{{ submitting ? '正在登录…' : '登录' }}</span>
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

          <p class="login-hint">{{ useMock ? '当前为前端演示模式，任意非空账号即可进入' : '本机开发环境默认账号已预填' }}</p>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.login {
  position: relative;
  z-index: 1;
  height: 100dvh;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(380px, 520px);
  background: var(--stage);
  overflow: hidden;
}
/* 左侧画布：深色环境光 + 网格
 * 注意：这里不再放「大尺寸 + filter: blur() + 无限动画」的光斑。
 * 那种图层在 Intel 核显等合成路径上每帧都要重栅格化几十万像素的高斯模糊，
 * 表现为整屏闪烁、文字/刻度整块丢帧（用户截图即此现象）。环境光改为
 * 一次性栅格化的静态 radial-gradient，观感一致但不产生每帧合成开销。 */
.login-canvas {
  position: relative;
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: 28px 42px 26px;
  overflow: hidden;
  background:
    radial-gradient(58% 52% at 20% 2%, rgba(145, 168, 204, 0.15), transparent 66%),
    radial-gradient(44% 40% at 82% 98%, rgba(122, 96, 204, 0.11), transparent 66%),
    linear-gradient(160deg, #0d1013, #07090b 70%);
}
.canvas-grid {
  position: absolute;
  inset: 0;
  pointer-events: none;
  opacity: 0.5;
  background-image:
    linear-gradient(rgba(255, 255, 255, 0.03) 1px, transparent 1px),
    linear-gradient(90deg, rgba(255, 255, 255, 0.03) 1px, transparent 1px);
  background-size: 56px 56px;
  mask-image: radial-gradient(80% 70% at 40% 30%, #000 20%, transparent 80%);
}

.login-brand { position: relative; display: flex; align-items: center; gap: 11px; }
.brand-mark {
  display: inline-flex; align-items: center; justify-content: center;
  width: 34px; height: 34px; border-radius: 12px;
  background: radial-gradient(circle at 32% 26%, rgba(255, 255, 255, 0.22), transparent 42%), linear-gradient(150deg, #20262b, #0b0e10);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.16), inset 0 -1px 0 rgba(0, 0, 0, 0.6), 0 8px 20px rgba(0, 0, 0, 0.4);
}
.brand-dot { width: 8px; height: 8px; border-radius: 999px; background: var(--ok); box-shadow: 0 0 0 4px rgba(122, 205, 176, 0.14), 0 0 12px rgba(122, 205, 176, 0.55); }
.brand-name { font-size: 14px; font-weight: 700; letter-spacing: -0.02em; color: var(--txt); }
.brand-sub { margin-top: 2px; font-family: var(--font-mono); font-size: 9.5px; letter-spacing: 0.14em; color: var(--txt-3); }

.canvas-main {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 36px;
}
.canvas-copy { max-width: 560px; }
.eyebrow { display: inline-block; font-size: 11px; font-weight: 600; letter-spacing: 0.14em; color: var(--txt-3); }
.login-title {
  margin-top: 16px;
  display: flex;
  flex-direction: column;
  font-size: clamp(30px, 3.4vw, 46px);
  line-height: 1.14;
  font-weight: 720;
  letter-spacing: -0.045em;
  color: var(--txt);
}
.login-lead { margin-top: 18px; max-width: 480px; font-size: 13px; line-height: 1.8; color: var(--txt-2); }

.login-plate {
  position: relative;
  border: 1px solid var(--glass-line-soft);
  background: linear-gradient(150deg, rgba(255, 255, 255, 0.055), rgba(255, 255, 255, 0.015));
  box-shadow: var(--edge), 0 10px 30px rgba(0, 0, 0, 0.25);
  /* 玻璃片一律不用 backdrop-filter：只要背景里有动画层，Chrome 就会每帧
   * 重算一次背景模糊，核显上退化成整屏闪屏（与弹窗遮罩同一根因）。
   * 底色本身是深色渐变，去掉模糊后观感几乎一致。 */
}
.is-dial { width: 236px; height: 236px; flex: none; border-radius: 50%; display: grid; place-items: center; }
.is-dial svg { position: absolute; inset: 10px; width: calc(100% - 20px); height: calc(100% - 20px); overflow: visible; }
/* 刻度只做整秒跳变：不加 transition 就不会每秒持续合成多帧，
 * 弱显卡上登录页稳态几乎零重绘（只剩时间数字本身）。 */
.dial-tick { stroke: rgba(255, 255, 255, 0.16); stroke-width: 0.5; stroke-linecap: round; }
.dial-tick.is-major { stroke: rgba(255, 255, 255, 0.34); stroke-width: 0.9; }
.dial-tick.is-on { stroke: rgba(155, 227, 90, 0.85); }
.dial-center { display: flex; flex-direction: column; align-items: center; gap: 4px; }
.dial-time { font-family: var(--font-mono); font-size: 26px; font-weight: 600; letter-spacing: 0.02em; color: var(--txt); }
.dial-date { font-family: var(--font-mono); font-size: 10px; letter-spacing: 0.12em; color: var(--txt-3); }

.canvas-plates { position: relative; display: flex; gap: 14px; align-items: stretch; flex-wrap: wrap; }
.is-health { display: flex; align-items: center; gap: 9px; height: 46px; padding: 0 16px; border-radius: 14px; }
.is-health .eyebrow { font-size: 10px; }
.is-health b { font-size: 12px; color: var(--txt); font-weight: 620; }
.health-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--sev); box-shadow: 0 0 0 3px rgba(255, 90, 80, 0.14); }
.health-dot.is-ok { background: var(--ok); box-shadow: 0 0 0 3px rgba(122, 205, 176, 0.14); }
.plate-sub { font-family: var(--font-mono); font-size: 12px; color: var(--txt-2); }
.plate-sub .unit { margin-left: 3px; font-size: 9.5px; color: var(--txt-3); }

.cap-list { flex: 1; min-width: 320px; display: grid; grid-template-columns: 1fr 1fr; gap: 2px 20px; margin: 0; padding: 8px 16px; border-radius: 14px; list-style: none; }
.cap-item { display: flex; gap: 9px; padding: 7px 0; min-width: 0; }
.cap-ico { width: 26px; height: 26px; border-radius: 8px; display: grid; place-items: center; flex: none; color: var(--txt-2); background: rgba(255, 255, 255, 0.045); border: 1px solid var(--line); }
.cap-body { display: flex; flex-direction: column; min-width: 0; }
.cap-title { font-size: 11.5px; font-weight: 640; color: var(--txt); }
.cap-desc { margin-top: 2px; font-size: 10.5px; line-height: 1.5; color: var(--txt-3); }
.login-foot { position: relative; margin-top: 16px; font-size: 10.5px; color: var(--txt-3); letter-spacing: 0.02em; }

/* 右侧登录卡 */
.login-side {
  position: relative;
  display: grid;
  place-items: center;
  padding: 40px;
  background: radial-gradient(70% 60% at 70% 30%, rgba(145, 168, 204, 0.06), transparent 70%), #0a0c0e;
  border-left: 1px solid var(--line);
}
/* 右侧登录卡
 * 卡片来自 .m-float，自带 backdrop-filter: blur(30px)。登录页背景里只要有
 * 动画图层，Chrome 就会把卡片区域的高斯背景采样每帧重算一次；核显上直接
 * 退化成闪屏。这里改为近实色玻璃：视觉几乎无差别，但不再有背景采样。 */
.login-card {
  width: min(384px, 100%);
  border-radius: 24px;
  perspective: 900px;
  background:
    radial-gradient(100% 70% at 12% 0%, rgba(255, 255, 255, 0.06), transparent 56%),
    linear-gradient(150deg, rgba(28, 35, 47, 0.97), rgba(14, 19, 27, 0.97));
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
}
.login-card-inner { padding: 30px 28px 24px; }
.login-card-title { margin-top: 10px; font-size: 24px; font-weight: 720; letter-spacing: -0.035em; color: var(--txt); }
.login-card-sub { margin-top: 6px; font-size: 12px; color: var(--txt-2); }
.login-form { display: flex; flex-direction: column; gap: 14px; margin-top: 22px; }
.field { display: flex; flex-direction: column; gap: 7px; }
.field-label { font-size: 11.5px; font-weight: 600; color: var(--txt-2); }
.input-shell {
  display: flex; align-items: center; gap: 9px; height: 42px; padding: 0 12px;
  border: 1px solid var(--glass-line-soft); border-radius: 12px;
  background: rgba(0, 0, 0, 0.28);
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.4);
  color: var(--txt-3);
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.input-shell:focus-within { border-color: var(--acc); box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.4), 0 0 0 3px rgba(145, 168, 204, 0.16); }
.input-shell input { flex: 1; min-width: 0; height: 100%; border: 0; outline: 0; background: transparent; color: var(--txt); font-size: 13px; }
.input-shell input::placeholder { color: var(--txt-3); }
.login-error { display: flex; align-items: center; gap: 7px; padding: 9px 11px; border-radius: 10px; background: var(--sev-bg); color: var(--sev); font-size: 12px; }
.login-submit-slot { margin-top: 4px; display: flex; justify-content: center; }
.login-submit {
  display: flex; align-items: center; justify-content: center; gap: 8px;
  width: 100%; height: 42px; border: 1px solid rgba(255, 255, 255, 0.16); border-radius: 12px;
  background: radial-gradient(circle at 18% 0%, rgba(255, 255, 255, 0.2), transparent 46%), linear-gradient(150deg, #a8b6cb, #6b7a92);
  color: #fff; font-size: 13px; font-weight: 650;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.4), 0 10px 24px rgba(48, 105, 230, 0.32), inset 0 1px 0 rgba(255, 255, 255, 0.28);
}
.login-submit:hover { filter: brightness(1.07); }
.login-submit:disabled { opacity: 0.7; cursor: default; }
.spinner { width: 14px; height: 14px; border-radius: 50%; border: 2px solid rgba(255, 255, 255, 0.7); border-right-color: transparent; animation: spin 0.7s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.success-orb { height: 42px; display: grid; place-items: center; color: var(--ok); }
.success-orb svg { stroke: currentColor; stroke-width: 2.4; stroke-linecap: round; stroke-linejoin: round; }
.login-hint { margin-top: 14px; text-align: center; font-size: 10.5px; color: var(--txt-3); }

@media (max-width: 1080px) {
  .login { grid-template-columns: minmax(0, 1fr); }
  /* 全屏覆盖层不再用 backdrop-filter（与弹窗遮罩同一根因），改用不透明度压暗 */
  .login-side { position: absolute; inset: 0; background: rgba(6, 8, 10, 0.88); border: 0; }
  .login-canvas { padding: 24px; }
  .is-dial { display: none; }
  .cap-list { display: none; }
}
</style>
