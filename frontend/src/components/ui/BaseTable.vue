<script setup lang="ts">
/* BaseTable：深色表格 —— 行 hover、空态插槽、列定义式 */
export interface TableColumn {
  key: string
  title: string
  width?: string
  align?: 'left' | 'center' | 'right'
  mono?: boolean
}

withDefaults(
  defineProps<{
    columns: TableColumn[]
    rows: unknown[]
    rowKey?: string
    loading?: boolean
    /* 默认平铺：表格直接融入工作区，不再套一层圆角边框。
       需要浮层/弹窗内成块展示时传 :flat="false"。 */
    flat?: boolean
    /* 最小宽度：列多/窄窗口时避免文字被压扁，超出容器改为横向滚动 */
    minWidth?: string
  }>(),
  { rowKey: 'id', loading: false, flat: true, minWidth: '' },
)

const emit = defineEmits<{ 'row-click': [row: unknown] }>()

function cell(row: unknown, key: string): unknown {
  return (row as Record<string, unknown>)[key]
}
</script>

<template>
  <div class="ui-table-wrap" :class="{ 'is-flat': flat }">
    <table class="ui-table" :style="{ minWidth: minWidth || undefined }">
      <thead>
        <tr>
          <th
            v-for="col in columns"
            :key="col.key"
            :style="{ width: col.width, textAlign: col.align ?? 'left' }"
          >
            {{ col.title }}
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-if="loading">
          <td :colspan="columns.length" class="ui-table__empty">加载中…</td>
        </tr>
        <template v-else-if="rows.length > 0">
          <tr v-for="row in rows" :key="String(cell(row, rowKey))" class="ui-table__row" @click="emit('row-click', row)">
            <td
              v-for="col in columns"
              :key="col.key"
              :class="{ mono: col.mono }"
              :style="{ textAlign: col.align ?? 'left' }"
            >
              <slot :name="`cell-${col.key}`" :row="row" :value="cell(row, col.key)">
                {{ cell(row, col.key) }}
              </slot>
            </td>
          </tr>
        </template>
        <tr v-else>
          <td :colspan="columns.length" class="ui-table__empty">
            <slot name="empty">暂无数据</slot>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.ui-table-wrap {
  border: 1px solid var(--glass-line);
  border-radius: 14px;
  overflow: auto;
  /* 显式细滚动条：暗色背景下系统浮层滚动条几乎不可见，用户会误以为内容被裁掉 */
  scrollbar-width: thin;
  scrollbar-color: rgba(187, 188, 203, 0.34) transparent;
  background:
    linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0) 34%),
    rgba(10, 14, 18, 0.42);
  box-shadow: var(--edge), var(--e1);
  background-clip: padding-box;
}
.ui-table-wrap::-webkit-scrollbar {
  width: 10px;
  height: 10px;
}
.ui-table-wrap::-webkit-scrollbar-track {
  background: transparent;
}
.ui-table-wrap::-webkit-scrollbar-thumb {
  border: 2px solid transparent;
  border-radius: 8px;
  background: rgba(187, 188, 203, 0.3);
  background-clip: content-box;
}
.ui-table-wrap::-webkit-scrollbar-thumb:hover {
  background: rgba(187, 188, 203, 0.5);
  background-clip: content-box;
}
/* 平铺模式：无外框、无阴影、无底色，表头与行分隔线直接落在工作区上 */
.ui-table-wrap.is-flat {
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  /* 单轴 auto + 另一轴 visible 会被浏览器换算成双轴 auto，这里显式声明避免行为漂移 */
  overflow: auto;
}
.ui-table-wrap.is-flat .ui-table {
  /* 列多时不再把每列压到看不清；容器窄就横向滚动（滚动条已在上面显式化） */
  min-width: 720px;
}
.ui-table-wrap.is-flat .ui-table th {
  background: transparent;
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
  border-bottom: 1px solid var(--border-subtle, var(--line-strong));
  padding-top: 8px;
  padding-bottom: 8px;
}
.ui-table-wrap.is-flat .ui-table td {
  height: var(--row-height, 52px);
  border-bottom: 1px solid rgba(187, 188, 203, 0.06);
}
.ui-table-wrap.is-flat .ui-table tbody tr:last-child td {
  border-bottom: 1px solid rgba(187, 188, 203, 0.06);
}
.ui-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.ui-table th {
  text-align: left;
  font-weight: 560;
  font-size: 10.5px;
  letter-spacing: 0.055em;
  text-transform: uppercase;
  color: var(--txt-3);
  background: rgba(255, 255, 255, 0.035);
  backdrop-filter: blur(14px) saturate(1.2);
  -webkit-backdrop-filter: blur(14px) saturate(1.2);
  padding: 11px 14px;
  border-bottom: 1px solid var(--line-strong);
  white-space: nowrap;
  position: sticky;
  top: 0;
  z-index: 1;
}
.ui-table td {
  padding: 11px 14px;
  border-bottom: 1px solid var(--line);
  color: var(--txt);
}
.ui-table tbody tr:last-child td {
  border-bottom: none;
}
.ui-table__row {
  cursor: default;
  transition: background 180ms var(--ease);
}
.ui-table__row:hover {
  background: rgba(255, 255, 255, 0.07);
}
.ui-table__empty {
  text-align: center;
  color: var(--txt-3);
  font-size: 12px;
  padding: 32px 12px;
}
/* 表格内按钮统一紧凑尺寸：避免操作列被撑宽、按钮换行导致行高参差 */
.ui-table :deep(.ui-btn) {
  height: 26px;
  padding: 0 9px;
  border-radius: 6px;
  font-size: 12px;
}
.ui-table td:has(.ui-btn) {
  white-space: nowrap;
}
</style>
