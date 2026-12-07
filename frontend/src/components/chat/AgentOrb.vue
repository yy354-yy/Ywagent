<script setup lang="ts">
/* 智能体形象：黑珍珠球体（黑曜石基底 + 珍珠银边缘 + 虹彩紫/雾霭蓝折光）
 * state：idle 静息 / thinking 思考（光泽流动）/ streaming 输出 / error 异常 */
withDefaults(defineProps<{ size?: number; state?: 'idle' | 'thinking' | 'streaming' | 'error' }>(), {
  size: 32,
  state: 'idle',
})
</script>

<template>
  <span class="orb" :class="`is-${state}`" :style="{ '--orb-size': `${size}px` }" aria-hidden="true">
    <span class="orb-halo" />
    <span class="orb-body" />
    <span class="orb-lustre" />
    <span class="orb-spec" />
    <span class="orb-rim" />
  </span>
</template>

<style scoped>
.orb {
  position: relative;
  display: inline-block;
  flex: none;
  width: var(--orb-size);
  height: var(--orb-size);
  border-radius: 50%;
  isolation: isolate;
  vertical-align: -0.18em;
}
.orb-body {
  position: absolute;
  inset: 0;
  border-radius: 50%;
  background:
    radial-gradient(circle at 30% 20%, rgba(255, 255, 255, 0.78), rgba(255, 255, 255, 0.14) 16%, transparent 36%),
    radial-gradient(circle at 74% 80%, rgba(137, 128, 170, 0.55), transparent 44%),
    radial-gradient(circle at 66% 28%, rgba(145, 168, 204, 0.42), transparent 46%),
    radial-gradient(circle at 50% 48%, #2b3344 0%, #151b27 46%, #070a10 80%);
  box-shadow:
    inset 0 1px 2px rgba(255, 255, 255, 0.3),
    inset 0 -0.28em 0.55em rgba(0, 0, 0, 0.78),
    0 0.12em 0.3em rgba(0, 0, 0, 0.5),
    0 0.3em 0.7em rgba(0, 0, 0, 0.34);
}
.orb-lustre {
  position: absolute;
  inset: 7%;
  border-radius: 50%;
  background: conic-gradient(
    from 198deg,
    transparent 0deg,
    rgba(187, 188, 203, 0.35) 42deg,
    transparent 96deg,
    rgba(137, 128, 170, 0.32) 176deg,
    transparent 232deg,
    rgba(145, 168, 204, 0.26) 300deg,
    transparent 348deg
  );
  filter: blur(0.055em);
  mix-blend-mode: screen;
  opacity: 0.6;
  animation: orb-turn 18s linear infinite;
}
.orb-spec {
  position: absolute;
  left: 21%;
  top: 13%;
  width: 27%;
  height: 19%;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.86);
  filter: blur(0.05em);
  transform: rotate(-26deg);
  opacity: 0.78;
}
.orb-rim {
  position: absolute;
  inset: 0;
  border-radius: 50%;
  box-shadow:
    inset 0 0 0 1px rgba(187, 188, 203, 0.3),
    inset 0 -1px 0 rgba(0, 0, 0, 0.55),
    inset 1px 0 0 rgba(255, 255, 255, 0.08);
}
.orb-halo {
  position: absolute;
  inset: -42%;
  border-radius: 50%;
  background: radial-gradient(circle, rgba(145, 168, 204, 0.3), rgba(137, 128, 170, 0.1) 46%, transparent 68%);
  opacity: 0;
  transition: opacity 0.4s ease;
  pointer-events: none;
}

/* 思考：外壳缓慢呼吸，光泽加快，光晕亮起 */
.orb.is-thinking .orb-halo {
  opacity: 0.95;
  animation: orb-breathe 2.6s ease-in-out infinite;
}
.orb.is-thinking .orb-lustre {
  animation-duration: 4.5s;
  opacity: 0.85;
}
.orb.is-thinking .orb-body {
  animation: orb-breathe-body 2.6s ease-in-out infinite;
}

/* 输出：轻微脉冲，不喧宾夺主 */
.orb.is-streaming .orb-halo {
  opacity: 0.55;
  animation: orb-breathe 3.4s ease-in-out infinite;
}
.orb.is-streaming .orb-lustre {
  animation-duration: 8s;
}

/* 异常：折射偏红 */
.orb.is-error .orb-lustre {
  background: conic-gradient(from 198deg, transparent, rgba(229, 134, 127, 0.4) 70deg, transparent 160deg, rgba(137, 128, 170, 0.28) 260deg, transparent 340deg);
}
.orb.is-error .orb-halo {
  background: radial-gradient(circle, rgba(229, 134, 127, 0.28), transparent 66%);
  opacity: 0.8;
}

@keyframes orb-turn {
  to {
    transform: rotate(360deg);
  }
}
@keyframes orb-breathe {
  0%,
  100% {
    transform: scale(0.94);
    opacity: 0.6;
  }
  50% {
    transform: scale(1.08);
    opacity: 1;
  }
}
@keyframes orb-breathe-body {
  0%,
  100% {
    filter: brightness(1);
  }
  50% {
    filter: brightness(1.18);
  }
}
@media (prefers-reduced-motion: reduce) {
  .orb-lustre,
  .orb-halo,
  .orb-body {
    animation: none !important;
  }
}
</style>
