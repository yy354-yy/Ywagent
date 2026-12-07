<script setup lang="ts">
/* 逐位滚动读数（移植 ref-scaffold/src/components/ui/Odometer.vue） */
import { computed, onMounted, ref } from 'vue'

const props = withDefaults(defineProps<{
  value: number | null | undefined
  decimals?: number
  group?: boolean
}>(), {
  decimals: 0,
  group: true,
})

const mounted = ref(false)
onMounted(() => {
  const settle = () => { mounted.value = true }
  if (document.hidden) return settle()
  requestAnimationFrame(settle)
  window.setTimeout(settle, 120)
})

const text = computed(() => {
  if (props.value === null || props.value === undefined || Number.isNaN(props.value)) return '—'
  return Number(props.value).toLocaleString('en-US', {
    minimumFractionDigits: props.decimals,
    maximumFractionDigits: props.decimals,
    useGrouping: props.group,
  })
})

const chars = computed(() => {
  const list = [...text.value]
  const dot = list.indexOf('.')
  return list.map((ch, i) => ({
    ch,
    key: list.length - i,
    digit: /\d/.test(ch) ? Number(ch) : null,
    fraction: dot !== -1 && i > dot,
  }))
})
</script>

<template>
  <span class="odometer tnum" :aria-label="text" role="img">
    <span
      v-for="c in chars"
      :key="c.key"
      :class="['odo-cell', { 'is-fraction': c.fraction, 'is-sep': c.digit === null }]"
      aria-hidden="true"
    >
      <span
        v-if="c.digit !== null"
        class="odo-strip"
        :style="{ transform: `translateY(${-(mounted ? c.digit : 0) * 10}%)`, transitionDelay: `${(c.key % 6) * 40}ms` }"
      ><span v-for="n in 10" :key="n">{{ n - 1 }}</span></span>
      <template v-else>{{ c.ch }}</template>
    </span>
  </span>
</template>
