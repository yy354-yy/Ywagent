/* ============================================================
   动效唯一入口（移植自 ref-scaffold-master/src/composables/motion.ts）
   每条动效对应一种能量语态：蓄（输入）/ 放（开始工作）/ 导（进行中）/ 结（落定）/ 停摆（停止）
   ============================================================ */
import { gsap } from 'gsap'

export const EASE = Object.freeze({
  reveal: 'expo.out',
  glide: 'power4.out',
  exit: 'power2.in',
  swap: 'power2.inOut',
  settle: 'back.out(1.6)',
})

export const DUR = Object.freeze({
  press: 0.14,
  release: 0.46,
  hoverIn: 0.34,
  hoverOut: 0.42,
  slide: 0.52,
  pageOut: 0.18,
  pageIn: 0.62,
  overlayIn: 0.42,
  overlayOut: 0.2,
})

/* 对话工作台的统一时长表（用户规范：进场 500 / 输入岛 450 / 工具 250 /
 * 回答 180–300 / 工作区 400 / Tab 220 / 卡片 hover 180） */
export const CHAT_DUR = Object.freeze({
  entrance: 0.5,
  composer: 0.45,
  tool: 0.25,
  answer: 0.24,
  workspace: 0.4,
  tab: 0.22,
  hover: 0.18,
})

const reducedQuery = typeof window !== 'undefined' ? window.matchMedia('(prefers-reduced-motion: reduce)') : null

export function prefersReducedMotion() {
  return Boolean(reducedQuery?.matches)
}

function skipMotion() {
  return prefersReducedMotion() || (typeof document !== 'undefined' && document.hidden)
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) return
    /* 页面隐藏时把在跑的动画直接拨到终点：必须触发 onComplete，否则依赖
     * timeline 收尾的 transition done() 永远不会被调用（页面会卡在离场后空白）。 */
    gsap.globalTimeline.getChildren(false, true, true).forEach((t) => {
      try {
        t.progress(1)
      } catch {
        /* 单个 timeline 异常不影响其它 */
      }
    })
  })
}

export function afterTwoFrames(fn: () => void) {
  requestAnimationFrame(() => requestAnimationFrame(fn))
}

/* ── 按压反馈：事件委托，新控件命中即获得同一手感 ── */
const PRESSABLE = [
  '.btn', '.base-btn', '.icon-btn', '.nav-item', '.zone-switch button',
  '.segmented button', '.pg-btn', '.cmd-trigger', '.user-chip', '.menu-pop .menu-item',
  '.new-chat', '.msg-send',
].join(', ')

let pressInstalled = false
export function installPressFeedback() {
  if (pressInstalled || typeof window === 'undefined') return
  pressInstalled = true
  const pressed = new Set<Element>()
  const release = () => {
    pressed.forEach((el) => gsap.to(el, { scale: 1, duration: DUR.release, ease: EASE.settle, overwrite: 'auto' }))
    pressed.clear()
  }
  document.addEventListener('pointerdown', (event) => {
    if (skipMotion() || event.button !== 0) return
    const el = (event.target as Element | null)?.closest(PRESSABLE)
    if (!el || (el as HTMLButtonElement).disabled) return
    pressed.add(el)
    gsap.to(el, { scale: 0.955, duration: DUR.press, ease: 'power2.out', overwrite: 'auto' })
  }, { passive: true })
  window.addEventListener('pointerup', release, { passive: true })
  window.addEventListener('pointercancel', release, { passive: true })
}

/* ── 悬停抬起：只给可点卡片 ── */
let hoverInstalled = false
export function installHoverLift() {
  if (hoverInstalled || typeof window === 'undefined') return
  if (!window.matchMedia('(hover: hover)').matches) return
  hoverInstalled = true
  document.addEventListener('pointerover', (event) => {
    if (skipMotion()) return
    const el = (event.target as Element | null)?.closest('.lift')
    if (!el || el.contains(event.relatedTarget as Node | null)) return
    gsap.to(el, { y: -3, duration: DUR.hoverIn, ease: EASE.glide, overwrite: 'auto' })
  })
  document.addEventListener('pointerout', (event) => {
    const el = (event.target as Element | null)?.closest('.lift')
    if (!el || el.contains(event.relatedTarget as Node | null)) return
    gsap.to(el, { y: 0, duration: DUR.hoverOut, ease: EASE.settle, overwrite: 'auto' })
  })
}

/* ── 容器级指针光 ── */
export function trackGlow(event: PointerEvent) {
  const el = event.currentTarget as HTMLElement
  const rect = el.getBoundingClientRect()
  el.style.setProperty('--px', `${event.clientX - rect.left}px`)
  el.style.setProperty('--py', `${event.clientY - rect.top}px`)
}

/* ── 页面切换 ──
 * <Transition mode="out-in" :css="false"> 要求 enter/leave 钩子必须调用 done()，
 * 否则 Vue 会停在「旧页面已离场、新页面未插入」的中间态（主区域空白，切换标签页
 * 或动画被中断时尤其明显）。这里把 done 包成 once，并同时挂在 onComplete 与
 * onInterrupt 上，保证任何路径都恰好收尾一次。 */
function onceDone(done: () => void): () => void {
  let called = false
  return () => {
    if (called) return
    called = true
    done()
  }
}

export function pageLeave(el: Element, done: () => void) {
  const finish = onceDone(done)
  if (skipMotion()) {
    gsap.set(el, { clearProps: 'opacity,transform' })
    setTimeout(finish, 0)
    return
  }
  gsap.to(el, {
    opacity: 0,
    scale: 0.988,
    duration: DUR.pageOut,
    ease: EASE.exit,
    onComplete: finish,
    onInterrupt: finish,
  })
}

export function pageEnter(el: Element, done: () => void) {
  const page = el as HTMLElement
  const finish = onceDone(done)
  /* 先挂标记类，避免「类没加、动画也没跑」时 .reveal 停留在 opacity: 0 */
  page.classList.add('is-entrance-ready')
  if (skipMotion()) {
    gsap.set(page, { clearProps: 'opacity,transform' })
    finish()
    return
  }
  const items = page.querySelectorAll('.reveal')
  gsap.set(page, { opacity: 1, scale: 0.994 })
  gsap.set(items, { opacity: 0, y: 12 })
  const settle = () => {
    /* 收尾时确保页面本身可见，且清掉残留在 .reveal 上的内联透明度 */
    gsap.set(page, { opacity: 1, clearProps: 'transform' })
    if (items.length) gsap.set(items, { opacity: 1, clearProps: 'opacity,transform' })
    finish()
  }
  const tl = gsap.timeline({ onComplete: settle, onInterrupt: settle })
  tl.to(page, { scale: 1, duration: DUR.pageIn, ease: EASE.glide }, 0)
  tl.to(items, { opacity: 1, y: 0, duration: DUR.pageIn, ease: EASE.reveal, stagger: { each: 0.05, from: 'start' }, clearProps: 'transform' }, 0.04)
}

/* ── 外壳入场 ── */
export function playShellEntrance(frame: HTMLElement) {
  if (skipMotion()) { frame.classList.add('is-entrance-ready'); return }
  const brand = frame.querySelectorAll('.rail-brand')
  const groups = frame.querySelectorAll('.nav-group, .zone-switch, .new-chat')
  const top = frame.querySelectorAll('.topbar > *')
  const tl = gsap.timeline({ paused: true })
  tl.set([...brand, ...groups, ...top], { opacity: 0, y: 8 })
  tl.add(() => frame.classList.add('is-entrance-ready'))
  tl.to(brand, { opacity: 1, y: 0, duration: 0.6, ease: EASE.reveal }, 0)
  tl.to(groups, { opacity: 1, y: 0, duration: 0.55, ease: EASE.reveal, stagger: { each: 0.05, from: 'start' } }, 0.06)
  tl.to(top, { opacity: 1, y: 0, duration: 0.5, ease: EASE.reveal, stagger: 0.04 }, 0.12)
  tl.add(() => { gsap.set([...brand, ...groups, ...top], { clearProps: 'transform' }) })
  afterTwoFrames(() => tl.play(0))
}

/* ── 滑动玻璃块：导航选中、分段滑块共用 ── */
export function slideThumb(thumb: HTMLElement | null, target: HTMLElement | null, axis: 'x' | 'y', instant = false) {
  const parent = thumb?.offsetParent as HTMLElement | null
  if (!thumb || !target || !parent) return
  const pr = parent.getBoundingClientRect()
  const tr = target.getBoundingClientRect()
  const sx = parent.offsetWidth ? pr.width / parent.offsetWidth : 1
  const sy = parent.offsetHeight ? pr.height / parent.offsetHeight : 1
  const kx = sx > 0.01 ? sx : 1
  const ky = sy > 0.01 ? sy : 1
  const props = axis === 'y'
    ? { y: (tr.top - pr.top) / ky - parent.clientTop + parent.scrollTop, height: tr.height / ky }
    : { x: (tr.left - pr.left) / kx - parent.clientLeft + parent.scrollLeft, width: tr.width / kx }
  if (instant || skipMotion()) { gsap.set(thumb, props); return }
  gsap.to(thumb, { ...props, duration: DUR.slide, ease: EASE.glide, overwrite: true })
}

/* ── 浮层 ── */
export function overlayEnter(el: Element, done: () => void, kind: 'modal' | 'drawer' | 'pop' = 'modal') {
  const panel = el.querySelector('.modal, .drawer, .palette') ?? el
  const finish = onceDone(done)
  if (skipMotion()) return finish()
  const tl = gsap.timeline({ onComplete: finish, onInterrupt: finish })
  if (kind === 'pop') {
    tl.fromTo(el, { opacity: 0, y: -6, scale: 0.98 }, { opacity: 1, y: 0, scale: 1, duration: 0.3, ease: EASE.reveal, clearProps: 'transform' })
    return
  }
  tl.fromTo(el, { opacity: 0 }, { opacity: 1, duration: 0.2, ease: 'power1.out' }, 0)
  if (kind === 'drawer') {
    tl.fromTo(panel, { x: 36, opacity: 0 }, { x: 0, opacity: 1, duration: DUR.overlayIn + 0.1, ease: EASE.glide, clearProps: 'transform' }, 0)
  } else {
    tl.fromTo(panel, { y: 14, scale: 0.975, opacity: 0 }, { y: 0, scale: 1, opacity: 1, duration: DUR.overlayIn, ease: EASE.reveal, clearProps: 'transform,transformOrigin' }, 0.02)
  }
}

export function overlayLeave(el: Element, done: () => void, kind: 'modal' | 'drawer' | 'pop' = 'modal') {
  const finish = onceDone(done)
  if (skipMotion()) return finish()
  const panel = el.querySelector('.modal, .drawer, .palette') ?? el
  const tl = gsap.timeline({ onComplete: finish, onInterrupt: finish })
  if (kind === 'pop') { tl.to(el, { opacity: 0, y: -4, duration: 0.14, ease: EASE.exit }); return }
  if (kind === 'drawer') tl.to(panel, { x: 24, duration: DUR.overlayOut, ease: EASE.exit }, 0)
  else tl.to(panel, { scale: 0.94, opacity: 0, duration: DUR.overlayOut, ease: EASE.exit }, 0)
  tl.to(el, { opacity: 0, duration: DUR.overlayOut, ease: EASE.exit }, 0)
}

/* ── 列表行按阅读序出现 ── */
export function revealRows(rows: ArrayLike<Element>) {
  if (skipMotion() || !rows.length) return
  const list = Array.from(rows).slice(0, 14)
  gsap.fromTo(list, { opacity: 0, y: 6 }, { opacity: 1, y: 0, duration: 0.5, ease: EASE.reveal, stagger: { each: 0.025, from: 'start' }, clearProps: 'opacity,transform' })
}

export function settlePop(el: Element | null) {
  if (!el || skipMotion()) return
  gsap.fromTo(el, { scale: 0.6 }, { scale: 1, duration: 0.42, ease: EASE.settle, clearProps: 'transform' })
}

export function typeOut(text: string, write: (value: string) => void, done?: () => void, speed = 42) {
  if (skipMotion()) { write(text); done?.(); return () => {} }
  let i = 0
  write('')
  const timer = window.setInterval(() => {
    i += 1
    write(text.slice(0, i))
    if (i >= text.length) {
      window.clearInterval(timer)
      window.setTimeout(() => done?.(), 180)
    }
  }, speed)
  return () => window.clearInterval(timer)
}

export function revealCascade(container: Element | null, selector = ':scope > *', gap = 0.075) {
  if (!container || skipMotion()) return
  const items = Array.from(container.querySelectorAll(selector)).slice(0, 18)
  if (!items.length) return
  gsap.fromTo(items, { opacity: 0, y: 10 }, {
    opacity: 1, y: 0, duration: 0.56, ease: EASE.reveal, stagger: { each: gap, from: 'start' }, clearProps: 'opacity,transform', overwrite: 'auto',
  })
}

export function motionSkipped() {
  return skipMotion()
}

/* ── 对话输入岛：新会话上浮居中，首条消息后落回底部 ── */
export function setComposerLift(el: Element | null, y: number, animate = true) {
  if (!el) return
  if (skipMotion() || !animate) {
    gsap.set(el, { y })
    return
  }
  gsap.to(el, { y, duration: CHAT_DUR.composer, ease: 'power3.inOut', overwrite: 'auto' })
}

/* ── 运行工作区：按模式 A/B 展开或收起（宽度 + 透明度一起收） ── */
export function setDockWidth(el: Element | null, width: number, animate = true) {
  if (!el) return
  const target = Math.max(0, width)
  if (skipMotion() || !animate) {
    gsap.set(el, { width: target, autoAlpha: target > 0 ? 1 : 0 })
    return
  }
  gsap.to(el, {
    width: target,
    autoAlpha: target > 0 ? 1 : 0,
    duration: CHAT_DUR.workspace,
    ease: 'power3.inOut',
    overwrite: 'auto',
  })
}

export { gsap }
