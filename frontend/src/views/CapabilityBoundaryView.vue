<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import AppIcon from '@/components/icons/AppIcon.vue'

const route = useRoute()
const title = computed(() => String(route.meta.title ?? '配置能力'))
const group = computed(() => String(route.meta.group ?? '配置中心'))
const capability = computed(() => String(route.meta.capability ?? ''))
const backend = computed(() => String(route.meta.backend ?? '后端接口待补充'))
</script>

<template>
  <div class="page boundary-page">
    <header class="page-head">
      <div>
        <p class="page-kicker">{{ group }}</p>
        <h1 class="page-title">{{ title }}</h1>
        <p class="page-desc">{{ capability }}</p>
      </div>
    </header>
    <section class="status-panel">
      <div class="status-icon"><AppIcon name="node" :size="20" /></div>
      <div>
        <span class="status-label"><span class="dot" />接口待开发</span>
        <h2>前端入口已登记，暂不提供伪操作</h2>
        <p>{{ backend }}</p>
      </div>
    </section>
    <section class="contract-panel">
      <h2>接入约定</h2>
      <ul>
        <li>后端接口完成后沿用统一 Bearer 鉴权、错误信封和审计规范</li>
        <li>列表接口使用统一分页信封，状态修改使用 expected_revision 乐观锁</li>
        <li>未完成前不返回模拟成功结果，也不会写入本地假数据</li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.boundary-page { max-width: 1100px; }
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.status-panel {
  display: grid;
  grid-template-columns: 48px 1fr;
  gap: 16px;
  margin-top: 6px;
  padding: 22px;
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0)), rgba(14, 19, 23, 0.58);
  box-shadow: var(--edge), var(--e1);
}
.status-icon { width: 48px; height: 48px; display: grid; place-items: center; border-radius: 13px; background: var(--warn-bg); color: var(--warn); }
.status-label { display: flex; align-items: center; gap: 8px; color: var(--warn); font-size: 11.5px; }
.dot { width: 7px; height: 7px; border-radius: 50%; background: var(--warn); }
h2 { margin-top: 8px; font-size: 16px; font-weight: 620; letter-spacing: -0.015em; }
.status-panel p { margin-top: 8px; color: var(--txt-2); font-size: 12.5px; }
.contract-panel {
  margin-top: 14px;
  padding: 22px;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.03), rgba(255, 255, 255, 0)), rgba(14, 19, 23, 0.5);
  box-shadow: var(--edge);
}
.contract-panel h2 { margin: 0; font-size: 13px; }
.contract-panel ul { display: grid; gap: 9px; margin: 14px 0 0 18px; color: var(--txt-2); font-size: 12.5px; line-height: 1.7; }
</style>
