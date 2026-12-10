<script setup lang="ts">
/* 详情页模板：页头（标题 + 元信息 + 标签 + 操作）→ 双栏（left | right）→ 附加区块（below） */
withDefaults(
  defineProps<{
    title: string
    meta?: string
    kicker?: string
    backTo?: string
  }>(),
  { meta: '', kicker: '', backTo: '' },
)
</script>

<template>
  <div class="detail-page page">
    <header class="detail-page__hero">
      <div class="detail-page__hero-main">
        <div v-if="kicker" class="detail-page__kicker">{{ kicker }}</div>
        <h1 class="page-title detail-page__title">{{ title }}</h1>
        <div v-if="meta" class="detail-page__meta mono">{{ meta }}</div>
        <div class="detail-page__tags"><slot name="tags" /></div>
      </div>
      <div class="detail-page__actions"><slot name="actions" /></div>
    </header>
    <slot name="notice" />
    <div class="detail-page__columns">
      <section class="detail-page__col">
        <slot name="left" />
      </section>
      <section class="detail-page__col">
        <slot name="right" />
      </section>
    </div>
    <slot name="below" />
  </div>
</template>

<style scoped>
.detail-page {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-height: 100%;
}
.detail-page__hero {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--line);
}
.detail-page__hero-main {
  min-width: 0;
}
.detail-page__kicker {
  margin-bottom: 6px;
  font-family: var(--font-mono);
  font-size: 9.5px;
  letter-spacing: 0.18em;
  text-transform: uppercase;
  color: var(--acc);
}
.detail-page__title {
  max-width: 820px;
}
.detail-page__meta {
  margin-top: 7px;
  font-size: 10.5px;
  color: var(--txt-3);
  line-height: 1.6;
  word-break: break-all;
}
.detail-page__tags {
  margin-top: 10px;
  display: flex;
  gap: 7px;
  flex-wrap: wrap;
  align-items: center;
}
.detail-page__actions {
  display: flex;
  gap: 7px;
  flex: none;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.detail-page__columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.06fr);
  gap: 14px;
  align-items: start;
}
.detail-page__col {
  min-width: 0;
  padding: 0 0 0 2px;
  border-radius: 0;
  border: 0;
  background: transparent;
  box-shadow: none;
}
.detail-page__col + .detail-page__col {
  padding-left: 28px;
  border-left: 1px solid var(--border-subtle);
}
@media (max-width: 1100px) {
  .detail-page__columns {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 860px) {
  .detail-page__hero {
    flex-direction: column;
  }
  .detail-page__actions {
    justify-content: flex-start;
  }
}
</style>
