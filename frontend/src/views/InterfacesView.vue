<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import MoreActions from '@/components/ui/MoreActions.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { CREDENTIAL_STATUS_LABELS, labelOf } from '@/utils/labels'
import {
  createApiKey,
  createEmbedToken,
  fetchApiKeys,
  fetchApiKeyUsage,
  fetchEmbedTokens,
  fetchPermissions,
  revokeApiKey,
  revokeEmbedToken,
  type AdminRow,
  type PermissionDto,
} from '@/api/endpoints'

const tab = ref<'keys' | 'tokens'>('keys')
const keys = ref<AdminRow[]>([])
const tokens = ref<AdminRow[]>([])
const loading = ref(false)
const error = ref('')
const toast = useToastStore()

const keyColumns: TableColumn[] = [
  { key: 'name', title: '名称', width: '180px' },
  { key: 'keyPrefix', title: 'Key 前缀', width: '150px', mono: true },
  { key: 'scopes', title: '权限范围' },
  { key: 'ownerApp', title: '所属应用', width: '150px' },
  { key: 'status', title: '状态', width: '90px' },
  { key: 'expiresAt', title: '失效时间', width: '170px', mono: true },
  { key: 'actions', title: '操作', width: '170px' },
]
const tokenColumns: TableColumn[] = [
  { key: 'assistantRef', title: '智能体', width: '170px', mono: true },
  { key: 'origins', title: '允许来源' },
  { key: 'scopes', title: '权限范围', width: '180px' },
  { key: 'expiresAt', title: '失效时间', width: '170px', mono: true },
  { key: 'status', title: '状态', width: '90px' },
  { key: 'actions', title: '操作', width: '90px' },
]

const message = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)
const idOf = (row: AdminRow) => Number(row.apiKeyId ?? row.keyId ?? row.tokenId ?? row.id)
const fmt = (value: unknown) => (typeof value === 'string' && value ? value.replace('T', ' ').slice(0, 19) : '—')

/** 状态由 revoked_at / expires_at 推导（后端不返回 status 列）。 */
function statusOf(row: AdminRow): string {
  if (row.revokedAt) return 'REVOKED'
  const expires = row.expiresAt
  if (typeof expires === 'string' && expires) {
    const ts = Date.parse(expires)
    if (!Number.isNaN(ts) && ts <= Date.now()) return 'EXPIRED'
  }
  return 'ACTIVE'
}
const toneOf = (status: string): 'ok' | 'warning' | 'neutral' =>
  status === 'ACTIVE' ? 'ok' : status === 'EXPIRED' ? 'warning' : 'neutral'

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [k, t] = await Promise.all([fetchApiKeys(), fetchEmbedTokens()])
    keys.value = k
    tokens.value = t
  } catch (e) {
    error.value = message(e, '接口凭据加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(() => {
  void load()
  void loadPermissions()
})

/* 权限目录（中文模块 + 中文名称），用于勾选而不是手填权限码 */
const permissions = ref<PermissionDto[]>([])

async function loadPermissions(): Promise<void> {
  try {
    permissions.value = await fetchPermissions()
  } catch {
    permissions.value = []
  }
}

const permissionGroups = computed(() => {
  const map = new Map<string, PermissionDto[]>()
  for (const p of permissions.value) {
    const key = p.group || '其他'
    if (!map.has(key)) map.set(key, [])
    map.get(key)!.push(p)
  }
  return [...map.entries()].map(([group, items]) => ({ group, items }))
})

async function revoke(row: AdminRow): Promise<void> {
  if (!window.confirm('吊销后立即失效，确认继续？')) return
  try {
    if (tab.value === 'keys') await revokeApiKey(idOf(row))
    else await revokeEmbedToken(idOf(row))
    toast.success('凭据已吊销')
    await load()
  } catch (e) {
    toast.error(message(e, '吊销失败'))
  }
}

/* ---------- 调用统计（3-5 TOKEN 监控） ---------- */
const usageOpen = ref(false)
const usageLoading = ref(false)
const usageRow = ref<AdminRow | null>(null)
const usageData = ref<AdminRow | null>(null)
const usageError = ref('')

async function openUsage(row: AdminRow): Promise<void> {
  usageRow.value = row
  usageData.value = null
  usageError.value = ''
  usageOpen.value = true
  usageLoading.value = true
  try {
    usageData.value = await fetchApiKeyUsage(Number(row.apiKeyId ?? 0), 7)
  } catch (e) {
    usageError.value = message(e, '调用统计加载失败')
  } finally {
    usageLoading.value = false
  }
}

const usageDays = computed(() => (usageData.value?.byDay as AdminRow[] | undefined) ?? [])
const usageCaps = computed(() => (usageData.value?.byCapability as AdminRow[] | undefined) ?? [])

/* ---------- 签发 ---------- */
const open = ref(false)
const showMoreScopes = ref(false)
const saving = ref(false)
const secretValue = ref('')
const tokenVisible = ref(false)
const copied = ref('')
const issued = ref<AdminRow | null>(null)

const scopeOptions = computed(() =>
  tab.value === 'keys'
    ? ['openapi:invoke', 'agent:chat', 'knowledge:read']
    : ['agent:chat', 'knowledge:read'],
)
const defaultScopes = computed(() => (tab.value === 'keys' ? ['openapi:invoke'] : ['agent:chat']))

const form = reactive({
  name: '',
  scopes: ['openapi:invoke'] as string[],
  ownerApp: '',
  assistantRef: '',
  origins: 'https://example.com',
  ttlS: '900',
})

function begin(): void {
  issued.value = null
  secretValue.value = ''
  tokenVisible.value = false
  copied.value = ''
  Object.assign(form, {
    name: '', scopes: [...defaultScopes.value], ownerApp: '',
    assistantRef: '', origins: 'https://example.com', ttlS: '900',
  })
  open.value = true
}

function allScopes(): string[] {
  return [...new Set(form.scopes)]
}

function toggleScope(code: string): void {
  const index = form.scopes.indexOf(code)
  if (index >= 0) form.scopes.splice(index, 1)
  else form.scopes.push(code)
}

async function save(): Promise<void> {
  if (tab.value === 'keys' && !form.name.trim()) {
    toast.error('请填写凭据名称')
    return
  }
  if (!form.assistantRef.trim() && tab.value === 'tokens') {
    toast.error('请填写智能体引用')
    return
  }
  saving.value = true
  try {
    if (tab.value === 'keys') {
      const created = await createApiKey({
        name: form.name.trim(),
        scopes: allScopes(),
        ownerApp: form.ownerApp.trim() || null,
        assistantRef: form.assistantRef.trim() || null,
      })
      issued.value = created
      secretValue.value = String(created.apiKey ?? '')
    } else {
      const created = await createEmbedToken({
        assistantRef: form.assistantRef.trim(),
        origins: form.origins.split(',').map((x) => x.trim()).filter(Boolean),
        scopes: allScopes(),
        ttlS: Number(form.ttlS) || 900,
      })
      issued.value = created
      secretValue.value = String(created.token ?? '')
    }
    tokenVisible.value = true
    toast.success('凭据已签发，请立即保存明文')
    await load()
  } catch (e) {
    toast.error(message(e, '签发失败'))
  } finally {
    saving.value = false
  }
}

async function copyValue(): Promise<void> {
  if (!secretValue.value) return
  try {
    await navigator.clipboard.writeText(secretValue.value)
    copied.value = 'secret'
    window.setTimeout(() => { if (copied.value === 'secret') copied.value = '' }, 1600)
  } catch {
    toast.error('浏览器不允许自动复制，请手动选中文本')
  }
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">系统配置 · 开放接口</p>
        <h1 class="page-title">接口管理</h1>
              </div>
      <BaseButton type="primary" @click="begin">{{ tab === 'keys' ? '签发 API Key' : '签发内嵌令牌' }}</BaseButton>
    </header>

    <section class="endpoint">
      <div><span>OpenAI 兼容接口</span><code>POST /v1/chat/completions</code></div>
      <p>通过 <code>X-Api-Key</code> 或 Bearer 凭据调用，权限范围必须包含 <code>openapi:invoke</code></p>
    </section>

    <div class="tabs">
      <button :class="{ active: tab === 'keys' }" @click="tab = 'keys'">
        API Key <span>{{ keys.length }}</span>
      </button>
      <button :class="{ active: tab === 'tokens' }" @click="tab = 'tokens'">
        内嵌令牌 <span>{{ tokens.length }}</span>
      </button>
    </div>
    <div class="toolbar"><BaseButton @click="load">刷新</BaseButton></div>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable
      v-else-if="tab === 'keys'"
      :columns="keyColumns"
      :rows="keys"
      :loading="loading"
      row-key="apiKeyId"
    >
      <template #cell-scopes="{ value }">
        <code>{{ Array.isArray(value) ? value.join(', ') : value }}</code>
      </template>
      <template #cell-status="{ row }">
        <StatusTag :tone="toneOf(statusOf(row as AdminRow))" :text="labelOf(CREDENTIAL_STATUS_LABELS, statusOf(row as AdminRow))" />
      </template>
      <template #cell-expiresAt="{ value }"><span class="mono">{{ fmt(value) }}</span></template>
      <template #cell-actions="{ row }">
        <div class="row-actions">
          <BaseButton @click="openUsage(row as AdminRow)">调用统计</BaseButton>
          <MoreActions
            :actions="[
              { label: '吊销', danger: true, disabled: statusOf(row as AdminRow) !== 'ACTIVE', onClick: () => revoke(row as AdminRow) },
            ]"
          />
        </div>
      </template>
    </BaseTable>

    <BaseTable
      v-else
      :columns="tokenColumns"
      :rows="tokens"
      :loading="loading"
      row-key="tokenId"
    >
      <template #cell-origins="{ value }">
        <code>{{ Array.isArray(value) ? value.join(', ') : value }}</code>
      </template>
      <template #cell-scopes="{ value }">
        <code>{{ Array.isArray(value) ? value.join(', ') : value }}</code>
      </template>
      <template #cell-status="{ row }">
        <StatusTag :tone="toneOf(statusOf(row as AdminRow))" :text="labelOf(CREDENTIAL_STATUS_LABELS, statusOf(row as AdminRow))" />
      </template>
      <template #cell-expiresAt="{ value }"><span class="mono">{{ fmt(value) }}</span></template>
      <template #cell-actions="{ row }">
        <BaseButton
          type="danger"
          :disabled="statusOf(row as AdminRow) !== 'ACTIVE'"
          @click="revoke(row as AdminRow)"
        >吊销</BaseButton>
      </template>
    </BaseTable>

    <BaseDrawer v-model:open="open" :title="tab === 'keys' ? '签发 API Key' : '签发内嵌令牌'" :width="600">
      <div class="form">
        <template v-if="!issued">
          <template v-if="tab === 'keys'">
            <BaseInput v-model="form.name" label="凭据名称" placeholder="如：监控平台对接" />
            <BaseInput v-model="form.ownerApp" label="所属应用" placeholder="如：monitoring" />
          </template>
          <BaseInput
            v-model="form.assistantRef"
            label="智能体引用（可选）"
            placeholder="如：default"
          />
          <BaseInput
            v-if="tab === 'tokens'"
            v-model="form.origins"
            label="允许来源（逗号分隔）"
            placeholder="https://ops.example.com"
          />

          <div class="scopes">
            <span class="label">权限范围</span>
            <div class="chips">
              <button
                v-for="code in scopeOptions"
                :key="code"
                type="button"
                :class="['chip', { on: form.scopes.includes(code) }]"
                @click="toggleScope(code)"
              >{{ code }}</button>
            </div>
            <button type="button" class="link scopes-toggle" @click="showMoreScopes = !showMoreScopes">
              {{ showMoreScopes ? '收起更多权限' : '更多权限（按功能模块勾选）' }}
            </button>
            <div v-if="showMoreScopes" class="more-scopes">
              <div v-for="g in permissionGroups" :key="g.group" class="scope-group">
                <p class="scope-group-title">{{ g.group }}</p>
                <label v-for="p in g.items" :key="p.code" class="scope-item" :title="p.description">
                  <input
                    type="checkbox"
                    :checked="form.scopes.includes(p.code)"
                    @change="toggleScope(p.code)"
                  />
                  <span>{{ p.name }}</span>
                  <code>{{ p.code }}</code>
                </label>
              </div>
              <p v-if="!permissionGroups.length" class="hint">权限目录暂不可用，请稍后重试。</p>
            </div>
          </div>

          <BaseInput v-if="tab === 'tokens'" v-model="form.ttlS" label="有效期（秒，60–3600）" />
          <p class="hint">权限码决定凭据可调用的工具与接口；未登记或拼写错误的权限码会被后端拒绝。</p>
        </template>

        <section v-else class="secret">
          <header>
            <strong>{{ tab === 'keys' ? 'API Key 已签发' : '内嵌令牌已签发' }}</strong>
            <span class="badge">仅此一次</span>
          </header>
          <p>请立即复制并保存到调用方密钥管理。关闭窗口后平台只保留哈希，无法再次查看。</p>
          <dl>
            <dt>{{ tab === 'keys' ? 'API Key' : '令牌' }}</dt>
            <dd>
              <code>{{ tokenVisible ? secretValue : `${secretValue.slice(0, 8)}••••••${secretValue.slice(-4)}` }}</code>
              <button type="button" class="link" @click="tokenVisible = !tokenVisible">{{ tokenVisible ? '隐藏' : '显示' }}</button>
              <button type="button" class="link" @click="copyValue">{{ copied === 'secret' ? '已复制' : '复制' }}</button>
            </dd>
            <dt>失效时间</dt>
            <dd><code>{{ fmt(issued.expiresAt) }}</code></dd>
            <dt>权限范围</dt>
            <dd><code>{{ (issued.scopes as string[] | undefined)?.join(', ') || allScopes().join(', ') }}</code></dd>
          </dl>
        </section>
        <p v-if="issued" class="hint">调用示例：<code>{{ tab === 'keys' ? 'X-Api-Key: <key>' : 'Authorization: Bearer <token>' }}</code></p>
      </div>
      <template #footer>
        <BaseButton @click="open = false">{{ issued ? '关闭' : '取消' }}</BaseButton>
        <BaseButton v-if="!issued" type="primary" :loading="saving" @click="save">确认签发</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="usageOpen" title="调用统计（近 7 天）" :width="640">
      <div class="usage">
        <div class="usage-head">
          <div>
            <b>{{ usageRow?.name }}</b>
            <code>{{ usageRow?.keyPrefix }}</code>
          </div>
          <BaseButton :loading="usageLoading" @click="openUsage(usageRow as AdminRow)">刷新</BaseButton>
        </div>
        <ErrorState v-if="usageError" :text="usageError" @retry="openUsage(usageRow as AdminRow)" />
        <p v-else-if="usageLoading" class="hint">加载中…</p>
        <template v-else-if="usageData">
          <div class="metric-cards">
            <div><span>调用次数</span><b>{{ usageData.calls }}</b></div>
            <div><span>总 Token</span><b>{{ usageData.totalTokens }}</b></div>
            <div><span>平均耗时</span><b>{{ usageData.avgLatencyMs }} ms</b></div>
          </div>
          <h4>按天</h4>
          <BaseTable
            v-if="usageDays.length"
            :columns="[
              { key: 'day', title: '日期', width: '180px', mono: true },
              { key: 'calls', title: '调用', width: '100px', mono: true },
              { key: 'tokens', title: 'Token', width: '120px', mono: true },
            ]"
            :rows="usageDays"
            row-key="day"
          >
            <template #cell-day="{ value }"><span class="mono">{{ fmt(value) }}</span></template>
          </BaseTable>
          <p v-else class="hint">近 7 天没有调用记录。</p>
          <template v-if="usageCaps.length">
            <h4>按能力</h4>
            <BaseTable
              :columns="[
                { key: 'capability', title: '能力', width: '180px', mono: true },
                { key: 'calls', title: '调用', width: '100px', mono: true },
                { key: 'tokens', title: 'Token', width: '120px', mono: true },
              ]"
              :rows="usageCaps"
              row-key="capability"
            />
          </template>
        </template>
      </div>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page { width: 100%; }
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.endpoint {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  margin-top: 0;
  padding: 15px 18px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0)), rgba(14, 19, 23, 0.5);
  box-shadow: var(--edge);
}
.endpoint > div { display: flex; align-items: center; gap: 16px; }
.endpoint span { color: var(--txt-3); font-size: 12px; }
code { color: var(--txt-2); font: 12px var(--font-mono); }
.endpoint p { color: var(--txt-3); font-size: 12px; }
.tabs { display: flex; gap: 4px; margin-top: 24px; border-bottom: 1px solid var(--line); }
.tabs button { height: 40px; padding: 0 14px; border: 0; border-bottom: 2px solid transparent; background: none; color: var(--txt-2); cursor: pointer; }
.tabs button.active { color: var(--txt); border-bottom-color: var(--acc); }
.tabs span { margin-left: 6px; color: var(--txt-3); font: 11px var(--font-mono); }
.toolbar { height: 64px; display: flex; align-items: center; gap: 12px; color: var(--ok); font-size: 12px; }
.form { display: flex; flex-direction: column; gap: 16px; }
.label { color: var(--txt-2); font-size: 12px; }
.scopes { display: flex; flex-direction: column; gap: 8px; }
.chips { display: flex; gap: 8px; flex-wrap: wrap; }
.chip { padding: 5px 10px; border: 1px solid var(--line); border-radius: 999px; background: var(--panel-2); color: var(--txt-3); font: 11.5px var(--font-mono); cursor: pointer; }
.more-scopes { border: 1px solid var(--line); border-radius: 10px; background: var(--panel-2); padding: 8px 12px; }
.scopes-toggle { align-self: flex-start; font-size: 12px; }
.scope-group { margin-top: 10px; }
.scope-group-title { margin: 0 0 6px; font-size: 11.5px; font-weight: 600; color: var(--txt-3); }
.scope-item { display: flex; align-items: center; gap: 8px; padding: 4px 0; font-size: 12px; color: var(--txt-2); cursor: pointer; }
.scope-item code { margin-left: auto; font: 11px var(--font-mono); color: var(--txt-3); }
.chip.on { border-color: rgba(102, 163, 255, .55); background: var(--acc-12); color: var(--acc); }
.hint { color: var(--txt-3); font-size: 12px; line-height: 1.6; }
.hint code { color: var(--txt-2); }
.secret { padding: 16px; border: 1px solid rgba(226, 163, 54, .3); border-radius: 12px; background: var(--warn-bg); }
.secret header { display: flex; align-items: center; justify-content: space-between; }
.secret strong { font-weight: 500; }
.secret p { margin: 4px 0 12px; color: var(--txt-2); font-size: 12px; line-height: 1.6; }
.secret dl { display: grid; grid-template-columns: 78px minmax(0, 1fr); gap: 10px 12px; font-size: 12.5px; }
.secret dt { color: var(--txt-3); }
.secret dd { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.secret code { overflow-wrap: anywhere; }
.badge { padding: 2px 8px; border: 1px solid var(--line-hi); border-radius: 999px; color: var(--txt-2); font-size: 11px; }
.link { padding: 0; border: 0; background: none; color: var(--acc); font-size: 12px; cursor: pointer; }
.row-actions { display: flex; gap: 6px; white-space: nowrap; }
.usage { display: flex; flex-direction: column; gap: 14px; }
.usage-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.usage-head b { font-weight: 500; font-size: 13px; }
.usage-head code { margin-left: 8px; }
.metric-cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.metric-cards > div {
  display: flex; flex-direction: column; gap: 6px; padding: 12px;
  border: 1px solid var(--line); border-radius: 8px; background: var(--panel);
}
.metric-cards span { color: var(--txt-3); font-size: 11.5px; }
.metric-cards b { color: var(--txt); font: 600 18px var(--font-mono); }
.usage h4 { margin: 4px 0 0; color: var(--txt-2); font-size: 12.5px; font-weight: 600; }
</style>
