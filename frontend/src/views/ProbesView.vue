<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useToastStore } from '@/stores/toast'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import MoreActions from '@/components/ui/MoreActions.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { PROBE_REPORT_KIND_LABELS, PROBE_STATUS_LABELS, labelOf } from '@/utils/labels'
import {
  batchInstallProbes,
  createProbe,
  deleteProbe,
  downloadProbeBundle,
  fetchCredentials,
  fetchProbeAnsible,
  fetchProbeDetail,
  fetchProbeReports,
  fetchProbes,
  refreshProbeToken,
  reinstallProbe,
  revokeProbe,
  sshInstallProbes,
  updateProbeConfig,
  upgradeProbe,
  type AdminRow,
  type ProbeAnsibleTemplates,
} from '@/api/endpoints'
import type { CredentialDto } from '@/api/types'

const toast = useToastStore()

const rows = ref<AdminRow[]>([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)
const error = ref('')
const columns: TableColumn[] = [
  { key: 'name', title: '探针名称', width: '170px' },
  { key: 'hostIp', title: '服务器 IP', width: '130px', mono: true },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'resource', title: '服务器指标', width: '230px' },
  { key: 'lastHeartbeatAt', title: '最近心跳', width: '170px', mono: true },
  { key: 'actions', title: '操作', width: '130px' },
]
const value = (row: AdminRow, key: string) => row[key]
const idOf = (row: AdminRow) => Number(row.probeId ?? row.probe_id ?? row.id)
/** 页面统一用 effectiveStatus（按最近心跳实时判定），避免 beat 停摆时一直显示在线 */
const statusOf = (row: AdminRow): string =>
  String(row.effectiveStatus ?? row.effective_status ?? row.status ?? 'UNKNOWN')
const fmt = (v: unknown) => (typeof v === 'string' && v ? v.replace('T', ' ').slice(0, 19) : '—')
/** 采集快照需要 0.2.2+（0.2.1 的 inode 采集字段名写错，采集会整份失败）；低于此版本提示升级 */
const AGENT_MIN = '0.2.2'
function versionLt(current: unknown, floor: string): boolean {
  const text = String(current ?? '').replace(/^v/i, '').trim()
  if (!text) return true
  const a = text.split('.').map((p) => Number.parseInt(p, 10) || 0)
  const b = floor.split('.').map((p) => Number.parseInt(p, 10) || 0)
  for (let i = 0; i < Math.max(a.length, b.length); i += 1) {
    const x = a[i] ?? 0
    const y = b[i] ?? 0
    if (x !== y) return x < y
  }
  return false
}
const tone = (s: unknown): 'ok' | 'warning' | 'critical' | 'neutral' =>
  s === 'ACTIVE' ? 'ok'
    : s === 'UPGRADING' || s === 'PENDING_REGISTER' ? 'warning'
      : s === 'OFFLINE' || s === 'REVOKED' ? 'critical' : 'neutral'
function message(e: unknown, fallback: string) { return e instanceof Error ? e.message : fallback }

/** 平台地址若填本机回环，远端探针必然连不上——页面直接提示。 */
function isLocalUrl(url: string): boolean {
  return /\/\/(localhost|127\.0\.0\.1|\[::1\])(:|\/|$)/i.test(url.trim())
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const r = await fetchProbes(page.value, 50)
    rows.value = r.items
    total.value = r.total
  } catch (e) {
    error.value = message(e, '探针加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

/* ---------- 登记 / 重签：一次性注册凭据 ---------- */
const createOpen = ref(false)
const saving = ref(false)
const result = ref<AdminRow | null>(null)
const tokenVisible = ref(false)
const copied = ref('')
const form = reactive({
  name: '',
  hostIp: '',
  arch: 'x86_64',
  reportPeriodS: '60',
  heartbeatPeriodS: '30',
  tokenTtlS: '86400',
  installDir: '/opt/ywagent-probe',
  collectDir: '/var/log',
})

function resetForm(): void {
  Object.assign(form, {
    name: '', hostIp: '', arch: 'x86_64', reportPeriodS: '60',
    heartbeatPeriodS: '30', tokenTtlS: '86400',
    installDir: '/opt/ywagent-probe', collectDir: '/var/log',
  })
  result.value = null
  tokenVisible.value = false
  copied.value = ''
}

function showResult(payload: AdminRow): void {
  result.value = payload
  tokenVisible.value = false
  copied.value = ''
  createOpen.value = true
}

async function save(): Promise<void> {
  if (!form.name.trim()) {
    toast.error('请填写探针名称')
    return
  }
  saving.value = true
  result.value = null
  try {
    showResult(await createProbe({
      name: form.name.trim(),
      hostIp: form.hostIp || null,
      arch: form.arch || null,
      reportPeriodS: Number(form.reportPeriodS) || 60,
      heartbeatPeriodS: Number(form.heartbeatPeriodS) || 30,
      tokenTtlS: Number(form.tokenTtlS) || 86400,
      installDir: form.installDir || null,
      collectDir: form.collectDir || null,
    }))
    toast.success('探针已登记，请立即保存一次性注册凭据')
    await load()
  } catch (e) {
    toast.error(message(e, '登记失败'))
  } finally {
    saving.value = false
  }
}

/* 重签凭证：有效期可选（默认 24 小时） */
const renewOpen = ref(false)
const renewTarget = ref<AdminRow | null>(null)
const renewTtl = ref('86400')
const renewing = ref(false)

function openRenew(row: AdminRow): void {
  renewTarget.value = row
  renewTtl.value = '86400'
  renewOpen.value = true
}

async function submitRenew(): Promise<void> {
  if (!renewTarget.value) return
  renewing.value = true
  try {
    showResult(await refreshProbeToken(idOf(renewTarget.value), Number(renewTtl.value) || 86400))
    renewOpen.value = false
    toast.success('注册凭证已重新签发（旧凭证已作废）')
  } catch (e) {
    toast.error(message(e, '签发失败'))
  } finally {
    renewing.value = false
  }
}

/* 采集/心跳周期：改完下一次心跳下发，探针热更新 */
const configForm = reactive({ reportPeriodS: '60', heartbeatPeriodS: '30' })
const savingConfig = ref(false)

function syncConfigForm(row: AdminRow | null): void {
  configForm.reportPeriodS = String(row?.reportPeriodS ?? row?.report_period_s ?? 60)
  configForm.heartbeatPeriodS = String(row?.heartbeatPeriodS ?? row?.heartbeat_period_s ?? 30)
}

async function saveConfig(): Promise<void> {
  if (!detailProbeId.value) return
  const report = Number(configForm.reportPeriodS)
  const heartbeat = Number(configForm.heartbeatPeriodS)
  if (!(report >= 10 && report <= 3600) || !(heartbeat >= 10 && heartbeat <= 3600)) {
    toast.error('采集/心跳周期需在 10 ~ 3600 秒之间')
    return
  }
  savingConfig.value = true
  try {
    const updated = await updateProbeConfig(detailProbeId.value, {
      reportPeriodS: report,
      heartbeatPeriodS: heartbeat,
    })
    detail.value = { ...(detail.value ?? {}), ...updated }
    syncConfigForm(detail.value)
    const index = rows.value.findIndex((r) => idOf(r) === detailProbeId.value)
    if (index >= 0) rows.value[index] = { ...rows.value[index], ...updated }
    toast.success('已保存，探针将在下一个心跳（最长约 30 秒）按新周期采集')
  } catch (e) {
    toast.error(message(e, '保存失败'))
  } finally {
    savingConfig.value = false
  }
}

const heartbeatAge = computed<string>(() => {
  const raw = detail.value?.heartbeatAgeS
  const age = typeof raw === 'number' && Number.isFinite(raw) ? raw : null
  if (age === null) return '从未上报'
  if (age < 60) return `${Math.round(age)} 秒前`
  if (age < 3600) return `${Math.round(age / 60)} 分钟前`
  return `${(age / 3600).toFixed(1)} 小时前`
})

async function copy(label: string, text: unknown): Promise<void> {
  const raw = String(text ?? '')
  if (!raw) return
  try {
    await navigator.clipboard.writeText(raw)
    copied.value = label
    window.setTimeout(() => { if (copied.value === label) copied.value = '' }, 1600)
  } catch {
    toast.error('浏览器不允许自动复制，请手动选中文本')
  }
}

const token = () => String(result.value?.registerToken ?? result.value?.register_token ?? '')
const maskedToken = () => (token() ? `${token().slice(0, 6)}••••••${token().slice(-4)}` : '—')

async function revoke(row: AdminRow): Promise<void> {
  openRevoke(row)
}

async function remove(row: AdminRow): Promise<void> {
  const name = String(value(row, 'name') ?? '')
  if (!window.confirm(`确认删除探针「${name}」？\n\n将同时清理该探针的凭证、上报明细和升级历史，删除后不可恢复。`)) return
  try {
    const result = await deleteProbe(idOf(row))
    const deleted = (result.deleted ?? {}) as Record<string, unknown>
    toast.success(`已删除探针「${name}」（凭证 ${Number(deleted.credentials ?? 0)} 条、上报 ${Number(deleted.reports ?? 0)} 条、升级记录 ${Number(deleted.upgrades ?? 0)} 条）`)
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  }
}

/* ---------- 查看：服务器信息 + 上报明细 ---------- */
const detailOpen = ref(false)
const detailLoading = ref(false)
const detailError = ref('')
const detail = ref<AdminRow | null>(null)
const detailProbeId = ref(0)
const reports = ref<AdminRow[]>([])
const reportTotal = ref(0)
const reportPage = ref(1)
const reportKind = ref('')
const reportsLoading = ref(false)
const REPORT_PAGE_SIZE = 10
const reportTone = (kind: unknown): 'ok' | 'warning' | 'critical' | 'neutral' =>
  kind === 'ALERT' ? 'critical' : kind === 'RECOVERY' ? 'ok' : 'neutral'

const snapshot = computed<Record<string, unknown>>(
  () => (detail.value?.latestSnapshot as Record<string, unknown> | null | undefined) ?? {},
)
function rowSnapshot(row: AdminRow): Record<string, unknown> | null {
  const raw = row.latestSnapshot ?? row.latest_snapshot
  return raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : null
}
const num = (v: unknown): number | null =>
  typeof v === 'number' && Number.isFinite(v) ? v : null
const pct = (v: unknown): string => (num(v) === null ? '—' : `${(num(v) as number).toFixed(1)}%`)
const bytes = (v: unknown): string => {
  const n = num(v)
  if (n === null) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = n
  let index = 0
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index += 1 }
  return `${value.toFixed(index === 0 ? 0 : 1)} ${units[index]}`
}
const snapshotProcesses = computed<Array<{ name: string; alive: boolean }>>(() => {
  const raw = snapshot.value.processAlive
  if (!raw || typeof raw !== 'object') return []
  return Object.entries(raw as Record<string, unknown>).map(([name, alive]) => ({
    name, alive: Boolean(alive),
  }))
})
const credential = computed<Record<string, unknown>>(
  () => (detail.value?.credential as Record<string, unknown> | null | undefined) ?? {},
)
const pendingToken = computed<Record<string, unknown> | null>(() => {
  const value = credential.value.pendingToken
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : null
})

async function loadReports(page = 1): Promise<void> {
  if (!detailProbeId.value) return
  reportsLoading.value = true
  try {
    const r = await fetchProbeReports(detailProbeId.value, {
      kind: reportKind.value || undefined,
      page,
      pageSize: REPORT_PAGE_SIZE,
    })
    reports.value = r.items
    reportTotal.value = r.total
    reportPage.value = page
  } catch {
    reports.value = []
    reportTotal.value = 0
  } finally {
    reportsLoading.value = false
  }
}

async function reloadDetail(): Promise<void> {
  const id = detailProbeId.value
  if (!id) return
  detailError.value = ''
  detailLoading.value = true
  try {
    detail.value = await fetchProbeDetail(id)
    syncConfigForm(detail.value)
    await loadReports(reportPage.value)
  } catch (e) {
    detailError.value = message(e, '探针详情加载失败')
  } finally {
    detailLoading.value = false
  }
}

async function openDetail(row: AdminRow): Promise<void> {
  detailProbeId.value = idOf(row)
  detailOpen.value = true
  detailError.value = ''
  detailLoading.value = true
  detail.value = null
  reportKind.value = ''
  try {
    detail.value = await fetchProbeDetail(detailProbeId.value)
    syncConfigForm(detail.value)
    await loadReports(1)
  } catch (e) {
    detailError.value = message(e, '探针详情加载失败')
  } finally {
    detailLoading.value = false
  }
}

/* 详情打开时每 5 秒静默刷新快照，采集周期调到 10s 后接近准实时 */
let snapshotTimer: number | null = null

async function refreshSnapshot(): Promise<void> {
  if (!detailProbeId.value || detailLoading.value || !detailOpen.value) return
  try {
    const fresh = await fetchProbeDetail(detailProbeId.value)
    detail.value = fresh
    const index = rows.value.findIndex((r) => idOf(r) === detailProbeId.value)
    if (index >= 0) rows.value[index] = { ...rows.value[index], ...fresh }
  } catch {
    /* 轮询失败不打断页面，下次再试 */
  }
}

function startSnapshotPolling(): void {
  stopSnapshotPolling()
  snapshotTimer = window.setInterval(refreshSnapshot, 5000)
}

function stopSnapshotPolling(): void {
  if (snapshotTimer !== null) {
    window.clearInterval(snapshotTimer)
    snapshotTimer = null
  }
}

watch(detailOpen, (open) => { if (open) startSnapshotPolling(); else stopSnapshotPolling() })
onUnmounted(stopSnapshotPolling)

function payloadText(payload: unknown): string {
  if (!payload || typeof payload !== 'object') return '—'
  const p = payload as Record<string, unknown>
  if ('metric' in p) {
    return `${String(p.metric)}：${String(p.value ?? '—')}（阈值 ${String(p.limit ?? '—')}）`
  }
  return JSON.stringify(payload)
}

/* ---------- 升级 / 回滚 ---------- */
const upgradeOpen = ref(false)
const upgrading = ref(false)
const upgradeTarget = ref<AdminRow | null>(null)
const upgradeForm = reactive({
  action: 'UPGRADE' as 'UPGRADE' | 'ROLLBACK',
  toVersion: '',
  artifactUrl: '',
  sha256: '',
})

function openUpgrade(row: AdminRow): void {
  upgradeTarget.value = row
  Object.assign(upgradeForm, { action: 'UPGRADE', toVersion: '', artifactUrl: '', sha256: '' })
  upgradeOpen.value = true
}

async function submitUpgrade(): Promise<void> {
  if (!upgradeTarget.value || !upgradeForm.toVersion.trim()) {
    toast.error('请填写目标版本号')
    return
  }
  upgrading.value = true
  try {
    await upgradeProbe(idOf(upgradeTarget.value), {
      toVersion: upgradeForm.toVersion.trim(),
      action: upgradeForm.action,
      artifactUrl: upgradeForm.artifactUrl.trim() || null,
      sha256: upgradeForm.sha256.trim() || null,
    })
    toast.success(`${upgradeForm.action === 'ROLLBACK' ? '回滚' : '升级'}任务已下发`)
    upgradeOpen.value = false
    await load()
  } catch (e) {
    toast.error(message(e, '下发失败'))
  } finally {
    upgrading.value = false
  }
}

/* ---------- 接入方式 A/B/C：批量登记 / 部署包 / Ansible / SSH 直装 ---------- */
const defaultBaseUrl = `${window.location.protocol}//${window.location.hostname}:8000`
const accessOpen = ref(false)
const accessTab = ref<'bundle' | 'ansible'>('bundle')
const bundleForm = reactive({
  arch: 'x86_64',
  platformBaseUrl: defaultBaseUrl,
  environment: 'prod',
})
const bundleBusy = ref(false)
const ansible = ref<ProbeAnsibleTemplates | null>(null)
const ansibleBusy = ref(false)

async function downloadBundle(): Promise<void> {
  if (!bundleForm.platformBaseUrl.trim()) {
    toast.error('请填写探针能访问到的平台地址')
    return
  }
  bundleBusy.value = true
  try {
    await downloadProbeBundle({
      arch: bundleForm.arch,
      platformBaseUrl: bundleForm.platformBaseUrl.trim(),
      environment: bundleForm.environment.trim() || 'prod',
    })
    toast.success('部署包已开始下载（解压后执行 install-probe.sh）')
  } catch (e) {
    toast.error(message(e, '部署包生成失败'))
  } finally {
    bundleBusy.value = false
  }
}

async function loadAnsible(): Promise<void> {
  ansibleBusy.value = true
  try {
    ansible.value = await fetchProbeAnsible(bundleForm.arch)
  } catch (e) {
    toast.error(message(e, 'Ansible 模板获取失败'))
  } finally {
    ansibleBusy.value = false
  }
}

function saveText(filename: string, text: string): void {
  const blob = new Blob([text], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

/* 接入方式选择器：单台、批量、部署包、SSH 直装集中在一个入口 */
const chooserOpen = ref(false)

function openSingle(): void {
  chooserOpen.value = false
  resetForm()
  createOpen.value = true
}

function openBatch(): void {
  chooserOpen.value = false
  batchResult.value = null
  if (!batchRows.value.length) batchRows.value.push(emptyBatchRow())
  batchOpen.value = true
}

function openBundle(): void {
  chooserOpen.value = false
  accessOpen.value = true
}

/* 批量登记（A 路）：逐行独立字段，不再用逗号文本 */
interface BatchRow {
  name: string
  hostIp: string
  arch: string
  period: string
}

function emptyBatchRow(): BatchRow {
  return { name: '', hostIp: '', arch: 'x86_64', period: '60' }
}

const batchOpen = ref(false)
const batchRows = ref<BatchRow[]>([emptyBatchRow()])
const batchBusy = ref(false)
const batchResult = ref<AdminRow | null>(null)
const batchItems = computed<AdminRow[]>(
  () => ((batchResult.value?.results as AdminRow[] | undefined) ?? []),
)

function addBatchRow(): void {
  batchRows.value.push(emptyBatchRow())
}

function removeBatchRow(index: number): void {
  batchRows.value.splice(index, 1)
  if (!batchRows.value.length) batchRows.value.push(emptyBatchRow())
}

async function submitBatch(): Promise<void> {
  const filled = batchRows.value.filter((row) => row.name.trim() || row.hostIp.trim())
  if (!filled.length) {
    toast.error('请至少填写一台：名称 + 服务器 IP')
    return
  }
  const missingName = filled.findIndex((row) => !row.name.trim())
  if (missingName >= 0) {
    toast.error(`第 ${missingName + 1} 台缺少名称`)
    return
  }
  const missingHost = filled.findIndex((row) => !row.hostIp.trim())
  if (missingHost >= 0) {
    toast.error(`第 ${missingHost + 1} 台缺少服务器 IP`)
    return
  }
  const badHost = filled.find((row) => hostFormatError(row.hostIp.trim()))
  if (badHost) {
    toast.error(`「${badHost.hostIp}」主机地址有误：${hostFormatError(badHost.hostIp.trim())}`)
    return
  }
  const items = filled.map((row) => ({
    name: row.name.trim(),
    hostIp: row.hostIp.trim(),
    arch: row.arch,
    reportPeriodS: Number(row.period) || 60,
  }))
  batchBusy.value = true
  batchResult.value = null
  try {
    batchResult.value = await batchInstallProbes(items)
    toast.success(`已登记 ${String(batchResult.value.created ?? 0)} 台，失败 ${String(batchResult.value.failed ?? 0)} 台`)
    await load()
  } catch (e) {
    toast.error(message(e, '批量登记失败'))
  } finally {
    batchBusy.value = false
  }
}

function batchToken(row: AdminRow): string {
  return String(row.registerToken ?? row.register_token ?? '')
}

function rowError(row: AdminRow): string {
  const err = row.error as { message?: string } | undefined
  return String(err?.message ?? '登记失败')
}

/* SSH 直装（C 路）：逐行独立字段，不再用逗号文本 */
const sshOpen = ref(false)
const sshBusy = ref(false)
const sshResult = ref<AdminRow | null>(null)
const sshItems = computed<AdminRow[]>(
  () => ((sshResult.value?.results as AdminRow[] | undefined) ?? []),
)
const credentials = ref<CredentialDto[]>([])

interface SshRow {
  name: string
  host: string
  port: string
  username: string
}

function emptySshRow(): SshRow {
  return { name: '', host: '', port: '22', username: 'root' }
}

const sshRows = ref<SshRow[]>([emptySshRow()])
const sshForm = reactive({
  arch: 'x86_64',
  credentialId: '',
  password: '',
  sudoPassword: '',
  platformBaseUrl: defaultBaseUrl,
  environment: 'prod',
  allowUnknownHostKey: true,
  overwriteConfig: true,
  saveCredential: true,
  timeoutS: '180',
})

function addSshRow(): void {
  sshRows.value.push(emptySshRow())
}

function removeSshRow(index: number): void {
  sshRows.value.splice(index, 1)
  if (!sshRows.value.length) sshRows.value.push(emptySshRow())
}

async function loadSshCredentials(): Promise<void> {
  try {
    const page = await fetchCredentials({ pageSize: 100 })
    credentials.value = page.items
  } catch {
    credentials.value = []
  }
}

function openSsh(): void {
  chooserOpen.value = false
  sshResult.value = null
  if (!sshRows.value.length) sshRows.value.push(emptySshRow())
  sshOpen.value = true
  void loadSshCredentials()
}

/** 主机地址粗校验：拦住「11」「abc def」这类明显填错，避免到后端才在参数检查阶段失败 */
function hostFormatError(host: string): string {
  if (!host) return '主机地址为空'
  if (/\s/.test(host)) return '主机地址不能包含空格，请用英文逗号分隔名称和 IP'
  if (/^\d+$/.test(host)) return `「${host}」是纯数字，不是有效 IP；第二列应填 192.168.27.129 这样的地址`
  if (/^[\d.]+$/.test(host)) {
    const ok = /^(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)$/.test(host)
    if (!ok) return `「${host}」不是合法的 IPv4 地址`
  }
  return ''
}

const STAGE_LABELS: Record<string, string> = {
  prepare: '参数检查',
  connect: '连接服务器',
  extract: '解压部署包',
  install: '安装程序',
  config: '写入配置',
  register: '注册探针',
  start: '启动服务',
  check: '自检',
  done: '完成',
  unknown: '未知',
}

function stageLabel(stage: string): string {
  return STAGE_LABELS[stage] ?? (stage || '—')
}

async function submitSsh(): Promise<void> {
  const rows = sshRows.value.filter((row) => row.name.trim() || row.host.trim())
  if (!rows.length) {
    toast.error('请至少填写一台服务器：名称 + 主机 IP')
    return
  }
  const missingHost = rows.findIndex((row) => !row.host.trim())
  if (missingHost >= 0) {
    toast.error(`第 ${missingHost + 1} 台缺少主机 IP`)
    return
  }
  const badIndex = rows.findIndex((row) => hostFormatError(row.host.trim()))
  if (badIndex >= 0) {
    const row = rows[badIndex]
    toast.error(`第 ${badIndex + 1} 台「${row.name || row.host}」：${hostFormatError(row.host.trim())}`)
    return
  }
  if (!sshForm.credentialId && !sshForm.password.trim()) {
    toast.error('请选择密钥库凭据，或填写一次性密码')
    return
  }
  const platformUrl = sshForm.platformBaseUrl.trim()
  if (!platformUrl) {
    toast.error('请填写探针能访问到的平台地址')
    return
  }
  if (!/^https?:\/\//i.test(platformUrl)) {
    toast.error('平台地址必须以 http:// 或 https:// 开头，例如 http://192.168.27.1:8000')
    return
  }
  let platformHost = ''
  try {
    platformHost = new URL(platformUrl).hostname
  } catch {
    toast.error('平台地址格式不正确，例如 http://192.168.27.1:8000')
    return
  }
  const selfTarget = rows.find((row) => row.host.trim() === platformHost)
  if (selfTarget) {
    toast.error(`平台地址不能填目标服务器自己（${platformHost}）：探针会连自己而不是平台。请改成运行平台的机器地址，例如 http://192.168.27.1:8000`)
    return
  }
  const loopback = ['localhost', '127.0.0.1', '::1'].includes(platformHost.toLowerCase())
  const localTarget = rows.some((row) =>
    ['localhost', '127.0.0.1', '::1'].includes(row.host.trim().toLowerCase()))
  if (loopback && !localTarget) {
    toast.error('平台地址填的是回环地址，目标机上的探针连不到；请改成运行平台的机器内网 IP，例如 http://192.168.27.1:8000')
    return
  }
  sshBusy.value = true
  sshResult.value = null
  try {
    sshResult.value = await sshInstallProbes({
      hosts: rows.map((row) => ({
        name: row.name.trim() || row.host.trim(),
        host: row.host.trim(),
        port: Number(row.port) || 22,
        username: row.username.trim() || 'root',
        credentialId: sshForm.credentialId ? Number(sshForm.credentialId) : null,
        password: sshForm.password || null,
        sudoPassword: sshForm.sudoPassword || null,
        saveCredential: sshForm.saveCredential,
        reportPeriodS: 60,
      })),
      arch: sshForm.arch,
      platformBaseUrl: sshForm.platformBaseUrl.trim(),
      environment: sshForm.environment.trim() || 'prod',
      allowUnknownHostKey: sshForm.allowUnknownHostKey,
      overwriteConfig: sshForm.overwriteConfig,
      timeoutS: Number(sshForm.timeoutS) || 180,
    })
    const ok = Number(sshResult.value.succeeded ?? 0)
    const failed = Number(sshResult.value.failed ?? 0)
    const firstFail = (sshResult.value.results as AdminRow[] | undefined)?.find((r) => !r.ok)
    const rawMsg = String(firstFail?.message ?? '')
    const reasonMsg = rawMsg.length > 160 ? `…${rawMsg.slice(-160)}` : rawMsg
    const reason = firstFail
      ? `（首个失败：${String(firstFail.host ?? '—')} · ${stageLabel(String(firstFail.stage ?? ''))} · ${reasonMsg}）`
      : ''
    if (failed > 0) {
      toast.error(`SSH 直装完成：成功 ${ok} 台，失败 ${failed} 台${reason}`)
    } else {
      toast.success(`SSH 直装完成：成功 ${ok} 台`)
    }
    if (ok) await load()
  } catch (e) {
    toast.error(message(e, 'SSH 直装失败'))
  } finally {
    sshBusy.value = false
  }
}
/* ---------- 吊销：默认同时卸载服务器上的探针 ---------- */
const revokeOpen = ref(false)
const revokeBusy = ref(false)
const revokeElapsed = ref(0)
let revokeTimer: number | null = null
const revokeTarget = ref<AdminRow | null>(null)
const revokeForm = reactive({
  uninstall: true, port: '22', username: 'root', password: '', allowUnknownHostKey: true,
})

function startRevokeTimer(): void {
  revokeElapsed.value = 0
  if (revokeTimer !== null) window.clearInterval(revokeTimer)
  revokeTimer = window.setInterval(() => { revokeElapsed.value += 1 }, 1000)
}
function stopRevokeTimer(): void {
  if (revokeTimer !== null) { window.clearInterval(revokeTimer); revokeTimer = null }
}

function openRevoke(row: AdminRow): void {
  revokeTarget.value = row
  revokeForm.uninstall = true
  revokeForm.port = '22'
  revokeForm.username = 'root'
  revokeForm.password = ''
  revokeOpen.value = true
}

async function submitRevoke(): Promise<void> {
  if (!revokeTarget.value) return
  if (revokeForm.uninstall && !revokeTarget.value.hasDeployCredential
      && !revokeForm.password.trim()) {
    toast.error('该探针未保存部署凭据：请输入一次 SSH 密码，或取消勾选“同时卸载”只吊销身份')
    return
  }
  revokeBusy.value = true
  startRevokeTimer()
  try {
    const data = await revokeProbe(idOf(revokeTarget.value), {
      uninstall: revokeForm.uninstall,
      port: Number(revokeForm.port) || 22,
      username: revokeForm.username.trim() || 'root',
      password: revokeForm.password || undefined,
      allowUnknownHostKey: revokeForm.allowUnknownHostKey,
    })
    const un = (data.uninstall ?? null) as AdminRow | null
    if (!revokeForm.uninstall) {
      toast.success('探针已吊销（未卸载服务器上的程序）')
    } else if (un && un.ok) {
      toast.success('探针已吊销，服务器上的程序已卸载')
    } else {
      toast.error(`探针已吊销，但卸载未完成：${String(un?.message ?? '未保存部署凭据')}`)
    }
    revokeOpen.value = false
    detailOpen.value = false
    await load()
  } catch (e) {
    toast.error(message(e, '吊销失败'))
  } finally {
    revokeBusy.value = false
    stopRevokeTimer()
  }
}

/* ---------- 重装：复用探针记录，装完自动重启并采集自检 ---------- */
const reinstallOpen = ref(false)
const reinstallBusy = ref(false)
const reinstallElapsed = ref(0)
let reinstallTimer: number | null = null
const reinstallTarget = ref<AdminRow | null>(null)
const reinstallResult = ref<AdminRow | null>(null)
const reinstallForm = reactive({
  host: '', port: '22', username: 'root', password: '',
  platformBaseUrl: defaultBaseUrl, saveCredential: true, selftest: true, arch: 'x86_64',
})

function openReinstall(row: AdminRow): void {
  reinstallTarget.value = row
  reinstallResult.value = null
  reinstallForm.host = String(row.hostIp ?? '')
  reinstallForm.arch = String(row.arch ?? 'x86_64')
  reinstallForm.password = ''
  reinstallOpen.value = true
}

async function submitReinstall(): Promise<void> {
  if (!reinstallTarget.value) return
  if (!reinstallForm.password.trim()) {
    toast.error('请输入一次 SSH 密码（私钥部署暂请在 SSH 直装里操作）')
    return
  }
  reinstallBusy.value = true
  reinstallResult.value = null
  reinstallElapsed.value = 0
  if (reinstallTimer !== null) window.clearInterval(reinstallTimer)
  reinstallTimer = window.setInterval(() => { reinstallElapsed.value += 1 }, 1000)
  try {
    reinstallResult.value = await reinstallProbe(idOf(reinstallTarget.value), {
      platformBaseUrl: reinstallForm.platformBaseUrl.trim(),
      host: reinstallForm.host.trim() || undefined,
      port: Number(reinstallForm.port) || 22,
      username: reinstallForm.username.trim() || 'root',
      password: reinstallForm.password,
      allowUnknownHostKey: true,
      saveCredential: reinstallForm.saveCredential,
      selftest: reinstallForm.selftest,
      arch: reinstallForm.arch,
    })
    if (reinstallResult.value.ok) {
      toast.success('重装完成，探针已重启')
    } else {
      toast.error(`重装未完成：${String(reinstallResult.value.message ?? '')}`)
    }
    await load()
  } catch (e) {
    toast.error(message(e, '重装失败'))
  } finally {
    reinstallBusy.value = false
    if (reinstallTimer !== null) { window.clearInterval(reinstallTimer); reinstallTimer = null }
  }
}
</script>

<template>
  <ListPageTemplate v-model:page="page" title="探针管理" :total="total" :page-size="50" :loading="loading" @update:page="load">
    <template #actions>
      <div class="head-actions">
        <BaseButton type="primary" @click="chooserOpen = true">接入探针</BaseButton>
      </div>
    </template>
    <template #filters><BaseButton @click="load">刷新</BaseButton></template>
    
    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="rows" row-key="probeId" :loading="loading" min-width="860px">
      <template #cell-status="{ value: status, row }"><StatusTag :tone="tone(statusOf(row as AdminRow))" :text="labelOf(PROBE_STATUS_LABELS, statusOf(row as AdminRow))" /></template>
      <template #cell-resource="{ row }">
        <div v-if="rowSnapshot(row as AdminRow)" class="resource-cell">
          <span>CPU <b>{{ pct(rowSnapshot(row as AdminRow)?.cpuPercent) }}</b></span>
          <span>内存 <b>{{ pct(rowSnapshot(row as AdminRow)?.memPercent) }}</b></span>
          <span>磁盘 <b>{{ pct(rowSnapshot(row as AdminRow)?.diskPercent) }}</b></span>
        </div>
        <span v-else class="resource-empty">
          <template v-if="versionLt((row as AdminRow).agentVersion, AGENT_MIN)">
            未上报 · {{ String((row as AdminRow).agentVersion ?? '旧版') }} 需升级
          </template>
          <template v-else>未上报 · 点「查看」</template>
        </span>
      </template>
      <template #cell-lastHeartbeatAt="{ value: ts }"><span class="mono">{{ fmt(ts) }}</span></template>
      <template #cell-actions="{ row }">
        <div class="actions">
          <BaseButton @click="openDetail(row as AdminRow)">查看</BaseButton>
          <MoreActions
            :actions="[
              { label: '重签凭证', hidden: !['PENDING_REGISTER', 'EXPIRED'].includes(statusOf(row as AdminRow)), onClick: () => openRenew(row as AdminRow) },
              { label: '升级', hidden: !['ACTIVE', 'OFFLINE', 'UPGRADING'].includes(statusOf(row as AdminRow)), onClick: () => openUpgrade(row as AdminRow) },
              { label: '吊销', danger: true, hidden: !['ACTIVE', 'OFFLINE', 'UPGRADING'].includes(statusOf(row as AdminRow)), onClick: () => revoke(row as AdminRow) },
              { label: '删除', danger: true, hidden: !['PENDING_REGISTER', 'EXPIRED', 'REVOKED'].includes(statusOf(row as AdminRow)), onClick: () => remove(row as AdminRow) },
            ]"
          />
        </div>
      </template>
    </BaseTable>

    <BaseDrawer v-model:open="detailOpen" title="探针详情" :width="760">
      <div v-if="detailLoading" class="hint">正在加载探针详情…</div>
      <ErrorState v-else-if="detailError" :text="detailError" @retry="reloadDetail" />
      <div v-else-if="detail" class="form">
        <div class="detail-head">
          <div>
            <strong>{{ String(detail.name ?? '—') }}</strong>
            <span class="mono">{{ String(detail.hostIp ?? '—') }}</span>
          </div>
          <StatusTag :tone="tone(statusOf(detail))" :text="labelOf(PROBE_STATUS_LABELS, statusOf(detail))" />
        </div>

        <section class="panel">
          <header>
            <strong>服务器信息</strong>
            <span class="caption">最近心跳快照 · {{ fmt(detail.snapshotAt) }} · 每 5 秒自动刷新</span>
          </header>
          <template v-if="Object.keys(snapshot).length">
            <div class="metrics">
              <div><span>主机名</span><b class="mono">{{ String(snapshot.host ?? '—') }}</b></div>
              <div><span>CPU 使用率</span><b>{{ pct(snapshot.cpuPercent) }}</b></div>
              <div><span>内存使用率</span><b>{{ pct(snapshot.memPercent) }}</b></div>
              <div><span>磁盘使用率</span><b>{{ pct(snapshot.diskPercent) }}</b></div>
              <div><span>磁盘 inode</span><b>{{ pct(snapshot.diskInodePercent) }}</b></div>
              <div><span>负载 1 分钟</span><b>{{ num(snapshot.load1m) ?? '—' }}</b></div>
              <div><span>磁盘分区</span><b class="mono">{{ String(snapshot.diskPath ?? '—') }}</b></div>
              <div><span>环境标识</span><b>{{ String(snapshot.environment ?? '—') }}</b></div>
              <div><span>网络发送</span><b>{{ bytes(snapshot.netSentBytes) }}</b></div>
              <div><span>网络接收</span><b>{{ bytes(snapshot.netRecvBytes) }}</b></div>
              <div><span>网络错误</span><b>{{ num(snapshot.netErrTotal) ?? '—' }}</b></div>
              <div><span>网络丢包</span><b>{{ num(snapshot.netDropTotal) ?? '—' }}</b></div>
            </div>
            <div v-if="snapshotProcesses.length" class="process-list">
              <span class="caption">进程存活检查</span>
              <div class="chips">
                <StatusTag
                  v-for="p in snapshotProcesses"
                  :key="p.name"
                  :tone="p.alive ? 'ok' : 'critical'"
                  :text="`${p.name} · ${p.alive ? '存活' : '未运行'}`"
                />
              </div>
            </div>
          </template>
          <div v-else class="hint">
            <p>
              该探针心跳正常，但最近心跳没有携带采集快照（当前版本
              <b class="mono">{{ String(detail.agentVersion ?? '未知') }}</b>）。
            </p>
            <p>
              在线只代表心跳成功；CPU / 内存 / 磁盘来自心跳携带的采集快照。现在心跳已通但快照为空，
              最常见原因是服务器上仍在运行安装前的旧进程（安装脚本过去用
              <code>enable --now</code>，不会重启已在运行的进程）。
            </p>
            <p>
              <b>推荐：点右下角「重新安装」</b>，平台会自动上传最新部署包 → 注册 → 重启 → 采集自检，
              同一台服务器仍复用这条探针记录，不需要你登录服务器敲命令。重装后最多等一个心跳周期
              （{{ String(detail.heartbeatPeriodS ?? 30) }} 秒）即会出现指标。
            </p>
            <p v-if="versionLt(detail.agentVersion, AGENT_MIN)">
              当前版本低于 {{ AGENT_MIN }}，旧版采集器在部分主机上会整份采集失败，请通过「重新安装」升级。
            </p>
          </div>
        </section>

        <section class="panel">
          <header><strong>登记与运行</strong></header>
          <div class="kv">
            <div><span>探针 ID</span><b class="mono">{{ String(detail.probeId ?? detail.probe_id ?? '—') }}</b></div>
            <div><span>公开标识</span><b class="mono">{{ String(detail.publicId ?? '—') }}</b></div>
            <div><span>主机标识</span><b class="mono">{{ String(detail.hostIdentifier ?? '—') }}</b></div>
            <div><span>架构</span><b>{{ String(detail.arch ?? '—') }}</b></div>
            <div><span>探针版本</span><b class="mono">{{ String(detail.agentVersion ?? '—') }}</b></div>
            <div><span>最近心跳</span><b class="mono">{{ fmt(detail.lastHeartbeatAt) }}</b></div>
            <div><span>心跳年龄</span><b>{{ heartbeatAge }}</b></div>
            <div><span>离线阈值</span><b>{{ String(detail.offlineDeadlineS ?? '—') }} 秒无心跳</b></div>
            <div><span>连续丢失心跳</span><b>{{ String(detail.consecutiveMissed ?? 0) }}</b></div>
            <div><span>累计丢弃上报</span><b>{{ String(detail.droppedCountCumulative ?? 0) }}</b></div>
            <div><span>安装目录</span><b class="mono">{{ String(detail.installDir ?? '—') }}</b></div>
            <div><span>采集目录</span><b class="mono">{{ String(detail.collectDir ?? '—') }}</b></div>
            <div><span>登记时间</span><b class="mono">{{ fmt(detail.createdAt) }}</b></div>
            <div><span>登记人</span><b>{{ String(detail.createdBy ?? '—') }}</b></div>
          </div>
        </section>

        <section class="panel">
          <header>
            <strong>采集频率（准实时）</strong>
            <span class="caption">保存后由下一次心跳下发，探针无需重装</span>
          </header>
          <div class="grid">
            <BaseInput v-model="configForm.reportPeriodS" label="采集/上报周期（秒）" placeholder="10 ~ 3600" />
            <BaseInput v-model="configForm.heartbeatPeriodS" label="心跳周期（秒）" placeholder="10 ~ 3600" />
          </div>
          <div class="actions">
            <BaseButton type="primary" :loading="savingConfig" @click="saveConfig">保存采集频率</BaseButton>
          </div>
          <p class="hint">周期 10 ~ 3600 秒，下一个心跳生效（最长约 {{ String(detail.heartbeatPeriodS ?? 30) }} 秒）。</p>
        </section>

        <section class="panel">
          <header><strong>注册凭证</strong></header>
          <div v-if="detail.credential" class="kv">
            <div><span>凭证状态</span>
              <b>{{ credential.active ? '当前生效' : credential.revokedAt ? '已作废' : credential.consumedAt ? '已使用' : '待使用' }}</b>
            </div>
            <div><span>签发时间</span><b class="mono">{{ fmt(credential.issuedAt) }}</b></div>
            <div><span>过期时间</span><b class="mono">{{ fmt(credential.expiresAt) }}</b></div>
            <div><span>使用时间</span><b class="mono">{{ fmt(credential.consumedAt) }}</b></div>
            <div><span>身份凭证</span><b>{{ credential.identityIssued ? '已下发' : '未下发' }}</b></div>
          </div>
          <p v-else class="hint">没有凭证记录。</p>
          <p v-if="pendingToken" class="hint">
            另有 1 条未使用的令牌（{{ fmt(pendingToken.issuedAt) }} 签发，
            {{ pendingToken.expired ? '已过期' : `过期于 ${fmt(pendingToken.expiresAt)}` }}），
            通常是重装没有跑通留下的，不影响当前上报；重新安装会再签一条并作废旧的。
          </p>
          <p class="hint">为安全起见，注册令牌只在签发当次显示，这里不提供明文回看；遗失请用「重签凭证」。</p>
        </section>

        <section class="panel">
          <header>
            <strong>上报记录</strong>
            <span class="caption">共 {{ reportTotal }} 条 · 第 {{ reportPage }} 页</span>
          </header>
          <div class="report-tools">
            <label class="field">
              <span>类型</span>
              <select v-model="reportKind" @change="loadReports(1)">
                <option value="">全部</option>
                <option v-for="(text, code) in PROBE_REPORT_KIND_LABELS" :key="code" :value="code">{{ text }}</option>
              </select>
            </label>
            <BaseButton :loading="reportsLoading" @click="loadReports(reportPage)">刷新</BaseButton>
          </div>
          <div v-if="reports.length" class="reports">
            <div class="report-row report-head">
              <span>时间</span><span>类型</span><span>序号</span><span>去重</span><span>内容</span>
            </div>
            <div v-for="item in reports" :key="String(item.reportId ?? item.seq)" class="report-row">
              <span class="mono">{{ fmt(item.receivedAt ?? item.capturedAt) }}</span>
              <StatusTag :tone="reportTone(item.kind)" :text="labelOf(PROBE_REPORT_KIND_LABELS, item.kind ?? 'UNKNOWN')" />
              <span class="mono">{{ String(item.seq ?? '—') }}</span>
              <span class="mono">{{ item.backfillFlag ? '补传' : String(item.dedupResult ?? '—') }}</span>
              <span class="payload mono" :title="payloadText(item.payload)">{{ payloadText(item.payload) }}</span>
            </div>
          </div>
          <p v-else class="hint">{{ reportsLoading ? '加载中…' : '暂无上报记录。探针只在指标越线/恢复时产生告警与恢复记录，常态只发心跳。' }}</p>
          <div class="pager">
            <BaseButton :disabled="reportPage <= 1 || reportsLoading" @click="loadReports(reportPage - 1)">上一页</BaseButton>
            <BaseButton :disabled="reportPage * REPORT_PAGE_SIZE >= reportTotal || reportsLoading" @click="loadReports(reportPage + 1)">下一页</BaseButton>
          </div>
        </section>
      </div>
      <template #footer>
        <BaseButton @click="detailOpen = false">关闭</BaseButton>
        <BaseButton
          v-if="detail && statusOf(detail) !== 'REVOKED'"
          @click="detail && openReinstall(detail)"
        >重新安装</BaseButton>
        <BaseButton
          v-if="detail && ['ACTIVE', 'OFFLINE', 'UPGRADING'].includes(statusOf(detail))"
          @click="detail && openUpgrade(detail)"
        >升级 / 回滚</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="chooserOpen" title="接入探针" :width="720">
      <div class="form">
                <div class="access-cards">
          <button type="button" class="access-card" @click="openSingle">
            <b>A1 单台登记</b>
            <span>登记一台，拿一次性令牌，手动在服务器执行安装命令</span>
          </button>
          <button type="button" class="access-card" @click="openBatch">
            <b>A2 批量登记</b>
            <span>多台一起登记，逐台签发令牌；平台不连接服务器</span>
          </button>
          <button type="button" class="access-card" @click="openBundle">
            <b>B 部署包 / Ansible</b>
            <span>下载已填平台地址的部署包，或生成 Ansible 模板</span>
          </button>
          <button type="button" class="access-card" @click="openSsh">
            <b>C SSH 直装</b>
            <span>平台临时 SSH 连接，装完即断开；凭据不落库</span>
          </button>
        </div>
      </div>
      <template #footer>
        <BaseButton @click="chooserOpen = false">取消</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="createOpen" title="登记探针" :width="600">
      <div class="form">
        <BaseInput v-model="form.name" label="探针名称" placeholder="如：华东生产节点 01" />
        <div class="grid">
          <BaseInput v-model="form.hostIp" label="服务器 IP" placeholder="192.168.1.10" />
          <BaseInput v-model="form.arch" label="架构" placeholder="x86_64 / aarch64" />
        </div>
        <div class="grid">
          <BaseInput v-model="form.installDir" label="安装目录" />
          <BaseInput v-model="form.collectDir" label="采集目录" />
        </div>
        <div class="grid">
          <BaseInput v-model="form.reportPeriodS" label="采集/上报周期（秒）" placeholder="10 ~ 3600" />
          <BaseInput v-model="form.heartbeatPeriodS" label="心跳周期（秒）" placeholder="10 ~ 3600" />
        </div>
        <label class="field">
          <span>注册凭证有效期</span>
          <select v-model="form.tokenTtlS">
            <option value="3600">1 小时（临时调试）</option>
            <option value="86400">24 小时（默认）</option>
            <option value="604800">7 天</option>
            <option value="2592000">30 天</option>
          </select>
        </label>
        <p class="hint">登记后平台签发一次性注册凭据，需在有效期内用于探针首次注册；关闭后无法再次查看。</p>

        <section v-if="result" class="secret">
          <header>
            <strong>一次性注册凭据</strong>
            <span class="badge">{{ labelOf(PROBE_STATUS_LABELS, result.status ?? 'PENDING_REGISTER') }}</span>
          </header>
          <p>该凭据仅在本次签发时返回。请复制到探针安装命令或部署系统，完成后关闭此窗口。</p>
          <dl>
            <dt>探针 ID</dt>
            <dd>
              <code>{{ result.probeId ?? result.probe_id }}</code>
              <button type="button" class="link" @click="copy('id', result.probeId ?? result.probe_id)">{{ copied === 'id' ? '已复制' : '复制' }}</button>
            </dd>
            <dt>注册令牌</dt>
            <dd class="token">
              <code>{{ tokenVisible ? token() : maskedToken() }}</code>
              <button type="button" class="link" @click="tokenVisible = !tokenVisible">{{ tokenVisible ? '隐藏' : '显示' }}</button>
              <button type="button" class="link" @click="copy('token', token())">{{ copied === 'token' ? '已复制' : '复制' }}</button>
            </dd>
            <dt>过期时间</dt>
            <dd><code>{{ fmt(result.expiresAt ?? result.expires_at) }}</code></dd>
          </dl>
        </section>
      </div>
      <template #footer>
        <BaseButton @click="createOpen = false">关闭</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="save">登记并签发凭证</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="renewOpen" title="重签注册凭证" :width="480">
      <div class="form">
        <p class="hint">目标探针：{{ String(renewTarget?.name ?? '—') }}（当前状态 {{ labelOf(PROBE_STATUS_LABELS, statusOf(renewTarget ?? {})) }}）</p>
        <label class="field">
          <span>新凭证有效期</span>
          <select v-model="renewTtl">
            <option value="3600">1 小时（临时调试）</option>
            <option value="86400">24 小时（默认）</option>
            <option value="604800">7 天</option>
            <option value="2592000">30 天</option>
          </select>
        </label>
        <p class="hint">重签会立即作废旧凭证；新凭证只在签发当次显示，请及时复制到安装命令。</p>
      </div>
      <template #footer>
        <BaseButton @click="renewOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="renewing" @click="submitRenew">确认重签</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="upgradeOpen" title="升级 / 回滚探针" :width="520">
      <div class="form">
        <p class="hint">目标探针：{{ String(upgradeTarget?.name ?? '—') }}（当前版本 {{ String(upgradeTarget?.agentVersion ?? upgradeTarget?.agent_version ?? '未知') }}）</p>
        <div class="mode">
          <button :class="{ active: upgradeForm.action === 'UPGRADE' }" @click="upgradeForm.action = 'UPGRADE'">升级</button>
          <button :class="{ active: upgradeForm.action === 'ROLLBACK' }" @click="upgradeForm.action = 'ROLLBACK'">回滚</button>
        </div>
        <BaseInput v-model="upgradeForm.toVersion" :label="upgradeForm.action === 'ROLLBACK' ? '回滚目标版本' : '目标版本'" placeholder="如：1.4.2" />
        <BaseInput v-model="upgradeForm.artifactUrl" label="制品地址（可选）" placeholder="https://.../ywprobe-1.4.2.tar.gz" />
        <BaseInput v-model="upgradeForm.sha256" label="SHA-256（可选）" placeholder="用于校验下载制品" />
        <p class="hint">平台只做编排与留痕，实际下载/替换由探针侧完成；ARM 环境暂不提供安装包。</p>
      </div>
      <template #footer>
        <BaseButton @click="upgradeOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="upgrading" @click="submitUpgrade">确认下发</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="accessOpen" title="部署包 / Ansible 模板" :width="700">
      <div class="form">
        <div class="mode">
          <button :class="{ active: accessTab === 'bundle' }" @click="accessTab = 'bundle'">部署包</button>
          <button :class="{ active: accessTab === 'ansible' }" @click="accessTab = 'ansible'; loadAnsible()">Ansible</button>
        </div>
        <div class="grid">
          <label class="field"><span>目标架构</span>
            <select v-model="bundleForm.arch">
              <option value="x86_64">x86_64（常规服务器）</option>
              <option value="aarch64">aarch64（ARM / 麒麟，需先构建制品）</option>
            </select>
          </label>
          <BaseInput v-model="bundleForm.environment" label="环境标识" placeholder="prod" />
        </div>
        <BaseInput v-model="bundleForm.platformBaseUrl" label="平台地址（探针访问）" placeholder="http://192.168.1.20:8000" />
        <p v-if="isLocalUrl(bundleForm.platformBaseUrl)" class="hint warn">当前填的是本机回环地址，远端探针连不上；请改成平台服务器的内网 IP。</p>
        <p class="hint">必须是探针机器能访问到的地址，支持 http/https；内网无证书时用 http 即可（会自动开启 allow_insecure_http）。</p>

        <template v-if="accessTab === 'bundle'">
          <div class="steps">
            <p><b>1</b> 下载部署包并拷到目标服务器</p>
            <p><b>2</b> 解压后执行 <code>sudo bash install-probe.sh '&lt;注册令牌&gt;'</code></p>
            <p><b>3</b> 验收 <code>sudo -u ywprobe /usr/local/bin/ywprobe --check</code></p>
          </div>
          <p class="hint">注册令牌来自「登记探针」或「批量登记」结果，一次性使用；不传令牌则只安装不注册。</p>
        </template>

        <template v-else>
          <p class="hint">跳板机已装 Ansible 时使用：把部署包与 playbook 放同一目录，inventory 每台填一次性令牌后执行。</p>
          <div class="steps"><p><code>ansible-playbook -i inventory.ini install-probe.yml</code></p></div>
          <div v-if="ansible" class="tpl">
            <header><span>{{ ansible.playbookFilename }}</span><button type="button" class="link" @click="copy('playbook', ansible.playbook)">{{ copied === 'playbook' ? '已复制' : '复制' }}</button></header>
            <textarea readonly :value="ansible.playbook" rows="12" />
            <header><span>{{ ansible.inventoryFilename }}</span><button type="button" class="link" @click="copy('inventory', ansible.inventory)">{{ copied === 'inventory' ? '已复制' : '复制' }}</button></header>
            <textarea readonly :value="ansible.inventory" rows="6" />
            <p class="hint">配套部署包：{{ ansible.bundleFilename }}</p>
          </div>
          <p v-else class="hint">{{ ansibleBusy ? '正在生成模板…' : '点击上方「Ansible」生成模板' }}</p>
        </template>
      </div>
      <template #footer>
        <BaseButton @click="accessOpen = false">关闭</BaseButton>
        <template v-if="accessTab === 'bundle'">
          <BaseButton type="primary" :loading="bundleBusy" @click="downloadBundle">下载部署包</BaseButton>
        </template>
        <template v-else>
          <BaseButton :loading="ansibleBusy" @click="loadAnsible">重新生成</BaseButton>
          <BaseButton :disabled="!ansible" @click="ansible && saveText(ansible.inventoryFilename, ansible.inventory)">下载 inventory</BaseButton>
          <BaseButton type="primary" :disabled="!ansible" @click="ansible && saveText(ansible.playbookFilename, ansible.playbook)">下载 playbook</BaseButton>
        </template>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="batchOpen" title="批量登记探针" :width="760">
      <div class="form">
        <p class="hint">每台一行，字段独立填写。平台只登记并签发一次性令牌，不会连接服务器。</p>
        <div class="row-head batch-row">
          <span>名称</span><span>服务器 IP</span><span>架构</span><span>上报周期(s)</span><span></span>
        </div>
        <div v-for="(row, i) in batchRows" :key="i" class="row-line batch-row">
          <input v-model="row.name" class="cell" placeholder="华东生产节点 01" />
          <input v-model="row.hostIp" class="cell" placeholder="192.168.1.11" />
          <select v-model="row.arch" class="cell">
            <option value="x86_64">x86_64</option>
            <option value="aarch64">aarch64</option>
          </select>
          <input v-model="row.period" class="cell" placeholder="60" />
          <button type="button" class="row-del" @click="removeBatchRow(i)">删除</button>
        </div>
        <div><BaseButton @click="addBatchRow">+ 添加一台</BaseButton></div>
        <section v-if="batchItems.length" class="result">
          <header><strong>登记结果</strong><span>成功 {{ batchResult?.created ?? 0 }} / 失败 {{ batchResult?.failed ?? 0 }}</span></header>
          <div v-for="(item, i) in batchItems" :key="i" class="result-row">
            <StatusTag :tone="item.ok ? 'ok' : 'critical'" :text="item.ok ? '已登记' : '失败'" />
            <span class="mono">{{ String(item.name ?? item.hostIp ?? '—') }}</span>
            <template v-if="item.ok">
              <code class="tk">{{ batchToken(item) }}</code>
              <button type="button" class="link" @click="copy(`token-${i}`, batchToken(item))">{{ copied === `token-${i}` ? '已复制' : '复制令牌' }}</button>
              <button type="button" class="link" @click="copy(`cmd-${i}`, item.installCommand ?? item.install_command ?? '')">复制安装命令</button>
            </template>
            <span v-else class="err">{{ rowError(item) }}</span>
          </div>
        </section>
      </div>
      <template #footer>
        <BaseButton @click="batchOpen = false">关闭</BaseButton>
        <BaseButton type="primary" :loading="batchBusy" @click="submitBatch">开始登记</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="sshOpen" title="SSH 直装探针" :width="760">
      <div class="form">
        <div class="warn-box">仅用于 Linux + systemd 的紧急通道：平台只在你点击后连接一次，装完即断开，不保存密码。</div>
        <p class="hint">每台一行，字段独立填写；名称不填时用主机 IP 代替。</p>
        <div class="row-head ssh-row">
          <span>名称</span><span>主机 IP</span><span>端口</span><span>用户名</span><span></span>
        </div>
        <div v-for="(row, i) in sshRows" :key="i" class="row-line ssh-row">
          <input v-model="row.name" class="cell" placeholder="紧急节点 01" />
          <input v-model="row.host" class="cell" placeholder="192.168.27.129" />
          <input v-model="row.port" class="cell" placeholder="22" />
          <input v-model="row.username" class="cell" placeholder="root" />
          <button type="button" class="row-del" @click="removeSshRow(i)">删除</button>
        </div>
        <div><BaseButton @click="addSshRow">+ 添加一台</BaseButton></div>
        <div class="grid">
          <label class="field"><span>密钥库凭据（可选）</span>
            <select v-model="sshForm.credentialId">
              <option value="">使用一次性密码</option>
              <option v-for="c in credentials" :key="c.credentialId" :value="String(c.credentialId)">{{ c.name }}（{{ c.ownerModule || '通用' }}）</option>
            </select>
          </label>
          <BaseInput v-model="sshForm.sudoPassword" label="sudo 密码（非 root 需密码时）" type="password" placeholder="留空则尝试免密 sudo" />
        </div>
        <BaseInput v-if="!sshForm.credentialId" v-model="sshForm.password" label="一次性 SSH 密码" type="password" placeholder="仅本次使用，不落库、不写日志" />
        <div class="grid">
          <label class="field"><span>目标架构</span>
            <select v-model="sshForm.arch">
              <option value="x86_64">x86_64（常规服务器）</option>
              <option value="aarch64">aarch64（ARM / 麒麟，需先构建制品）</option>
            </select>
          </label>
          <BaseInput v-model="sshForm.timeoutS" label="单台超时（秒）" placeholder="180" />
        </div>
        <div class="grid">
          <BaseInput v-model="sshForm.platformBaseUrl" label="平台地址（探针访问）" placeholder="http://192.168.1.20:8000" />
          <BaseInput v-model="sshForm.environment" label="环境标识" placeholder="prod" />
        </div>
        <p v-if="isLocalUrl(sshForm.platformBaseUrl)" class="hint warn">当前填的是本机回环地址，远端探针连不上；请改成平台服务器的内网 IP。</p>
        <label class="check"><input v-model="sshForm.allowUnknownHostKey" type="checkbox" /> 允许首次连接未知主机指纹（内网新机器通常需要）</label>
        <label class="check"><input v-model="sshForm.overwriteConfig" type="checkbox" /> 覆盖目标机已有的 /etc/ywprobe/probe.yaml</label>
        <label class="check"><input v-model="sshForm.saveCredential" type="checkbox" /> 加密保存 SSH 部署凭据（吊销时自动卸载、重装时复用；不勾选则只用一次）</label>
        <p class="hint">默认用户名为 root；非 root 用户请改「用户名」列，平台会用一次 sudo 包住整段安装脚本。</p>

        <section v-if="sshItems.length" class="result">
          <header><strong>安装结果</strong><span>成功 {{ sshResult?.succeeded ?? 0 }} / 失败 {{ sshResult?.failed ?? 0 }}</span></header>
          <div v-for="(item, i) in sshItems" :key="i" class="result-row">
            <StatusTag :tone="item.ok ? 'ok' : 'critical'" :text="item.ok ? '成功' : '失败'" />
            <span class="mono">{{ String(item.host ?? '—') }}</span>
            <span class="stage">{{ stageLabel(String(item.stage ?? '')) }}</span>
            <span class="msg">{{ String(item.message ?? '') }}</span>
          </div>
        </section>
      </div>
      <template #footer>
        <BaseButton @click="sshOpen = false">关闭</BaseButton>
        <BaseButton type="primary" :loading="sshBusy" @click="submitSsh">开始安装</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="revokeOpen" title="吊销探针" :width="560">
      <div class="form">
        <p class="hint">吊销会立即作废该探针凭证；勾选后同时卸载服务器上的探针程序。</p>
        <div v-if="revokeTarget" class="kv">
          <div><span>探针</span><b>{{ String(revokeTarget.name ?? '—') }} · {{ String(revokeTarget.hostIp ?? '—') }}</b></div>
        </div>
        <label class="check"><input v-model="revokeForm.uninstall" type="checkbox" /> 同时卸载服务器上的探针</label>
        <template v-if="revokeForm.uninstall">
          <p v-if="revokeTarget?.hasDeployCredential" class="hint">
            该探针已保存部署凭据，平台会直接连接服务器卸载。
          </p>
          <template v-else>
            <p class="hint warn">
              该探针没有保存部署凭据，需要输入一次 SSH 密码才能卸载；也可以取消勾选只吊销身份。
            </p>
            <div class="grid">
              <BaseInput v-model="revokeForm.username" label="SSH 用户名" placeholder="root" />
              <BaseInput v-model="revokeForm.port" label="SSH 端口" placeholder="22" />
            </div>
            <BaseInput v-model="revokeForm.password" label="SSH 密码" type="password" placeholder="仅本次使用，不落库、不写日志" />
          </template>
        </template>
      </div>
      <template #footer>
        <span v-if="revokeBusy" class="hint">正在吊销并远程卸载…已 {{ revokeElapsed }} 秒（最多约 70 秒）</span>
        <BaseButton @click="revokeOpen = false">取消</BaseButton>
        <BaseButton type="danger" :loading="revokeBusy" @click="submitRevoke">确认吊销并卸载</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="reinstallOpen" title="重新安装探针" :width="640">
      <div class="form">
        <p class="hint">复用当前探针记录，推送最新部署包并自动安装、注册、重启。</p>
        <div class="grid">
          <BaseInput v-model="reinstallForm.host" label="服务器地址" placeholder="192.168.27.129" />
          <BaseInput v-model="reinstallForm.port" label="SSH 端口" placeholder="22" />
        </div>
        <div class="grid">
          <BaseInput v-model="reinstallForm.username" label="SSH 用户名" placeholder="root" />
          <BaseInput v-model="reinstallForm.password" label="SSH 密码" type="password" placeholder="仅本次使用；勾选保存则加密落库" />
        </div>
        <BaseInput v-model="reinstallForm.platformBaseUrl" label="平台地址（探针访问）" placeholder="http://192.168.1.20:8000" />
        <p v-if="isLocalUrl(reinstallForm.platformBaseUrl)" class="hint warn">
          本机回环地址远端探针连不上，请改成平台服务器的内网 IP。
        </p>
        <label class="check"><input v-model="reinstallForm.saveCredential" type="checkbox" /> 加密保存部署凭据（供后续吊销自动卸载 / 再次重装）</label>
        <label class="check"><input v-model="reinstallForm.selftest" type="checkbox" /> 安装后执行一次采集自检并显示输出（排查“在线无指标”）</label>
        <section v-if="reinstallResult" class="result">
          <header><strong>执行结果</strong><span>{{ stageLabel(String(reinstallResult.stage ?? '')) }}</span></header>
          <div class="result-row">
            <StatusTag :tone="reinstallResult.ok ? 'ok' : 'critical'" :text="reinstallResult.ok ? '成功' : '失败'" />
            <span class="msg">{{ String(reinstallResult.message ?? '') }}</span>
          </div>
          <div v-if="reinstallResult.selftestOutput" class="tpl">
            <header><span>采集自检输出</span></header>
            <textarea :value="String(reinstallResult.selftestOutput)" readonly rows="8" />
          </div>
        </section>
      </div>
      <template #footer>
        <span v-if="reinstallBusy" class="hint">正在上传部署包并安装…已 {{ reinstallElapsed }} 秒（首次离线安装依赖约 1~3 分钟）</span>
        <BaseButton @click="reinstallOpen = false">关闭</BaseButton>
        <BaseButton type="primary" :loading="reinstallBusy" @click="submitReinstall">开始重装</BaseButton>
      </template>
    </BaseDrawer>
  </ListPageTemplate>
</template>

<style scoped>
.caption { font-size: 12px; color: var(--txt-3); }
.actions { display: flex; gap: 8px; flex-wrap: nowrap; }
.form { display: flex; flex-direction: column; gap: 16px; }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.hint { color: var(--txt-3); font-size: 12px; line-height: 1.6; }
.hint.warn { color: var(--sev); }
.mode { width: max-content; display: flex; gap: 2px; padding: 3px; border: 1px solid var(--line); border-radius: 9px; background: var(--sidebar); }
.mode button { height: 28px; padding: 0 14px; border: 0; border-radius: 6px; background: transparent; color: var(--txt-3); font-size: 12px; cursor: pointer; }
.mode button.active { background: var(--active); color: var(--txt); }
.secret { padding: 16px; border: 1px solid rgba(226, 163, 54, .3); border-radius: 12px; background: var(--warn-bg); }
.secret header { display: flex; align-items: center; justify-content: space-between; }
.secret strong { font-weight: 500; }
.secret p { margin: 4px 0 12px; color: var(--txt-2); font-size: 12px; line-height: 1.6; }
.secret dl { display: grid; grid-template-columns: 84px minmax(0, 1fr); gap: 10px 12px; font-size: 12.5px; }
.secret dt { color: var(--txt-3); }
.secret dd { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.secret code { overflow-wrap: anywhere; font: 12px/1.5 var(--font-mono); }
.badge { padding: 2px 8px; border: 1px solid var(--line-hi); border-radius: 999px; color: var(--txt-2); font-size: 11px; }
.link { padding: 0; border: 0; background: none; color: var(--acc); font-size: 12px; cursor: pointer; }
.head-actions { display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.access-guide {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 4px 24px;
  margin: 0 0 14px;
  padding: 0 0 12px;
  border: 0;
  border-bottom: 1px solid var(--border-subtle);
  background: transparent;
  font-size: 12px;
  color: var(--txt-3);
  line-height: 1.6;
}
.access-guide b { display: block; margin-bottom: 2px; color: var(--txt-2); font-weight: 500; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field > span { font-size: 12px; color: var(--txt-2); }
.field select {
  height: 32px;
  padding: 0 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
}
.textarea {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel-2);
  color: var(--txt);
  font: 12.5px/1.6 var(--font-mono);
  resize: vertical;
}
.textarea:focus { outline: 2px solid var(--focus); outline-offset: 1px; border-color: var(--line-hi); }
.steps {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border: 1px dashed var(--line);
  border-radius: 10px;
  color: var(--txt-2);
  font-size: 12.5px;
}
.steps code, .hint code { font-family: var(--font-mono); font-size: 11.5px; }
.tpl header { display: flex; align-items: center; justify-content: space-between; margin: 8px 0 4px; color: var(--txt-2); font-size: 12px; }
.tpl textarea {
  width: 100%;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--sidebar);
  color: var(--txt-2);
  font: 11.5px/1.5 var(--font-mono);
  resize: vertical;
}
.result { display: flex; flex-direction: column; gap: 8px; padding: 14px; border: 1px solid var(--line); border-radius: 12px; background: var(--panel-2); }
.result header { display: flex; justify-content: space-between; color: var(--txt-2); font-size: 12.5px; }
.result-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding-top: 8px; border-top: 1px solid var(--line); color: var(--txt-2); font-size: 12px; }
.result-row .tk { max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font: 11.5px/1.5 var(--font-mono); }
.result-row .err { color: var(--sev); }
.result-row .stage { padding: 1px 8px; border: 1px solid var(--line-hi); border-radius: 999px; font-size: 11px; }
.result-row .msg { flex: 1 1 240px; overflow-wrap: anywhere; }
.check { display: flex; align-items: flex-start; gap: 8px; color: var(--txt-2); font-size: 12.5px; }
.check input { margin-top: 2px; accent-color: var(--acc); }
.warn-box {
  padding: 10px 12px;
  border: 1px solid rgba(226, 163, 54, .35);
  border-radius: 10px;
  background: var(--warn-bg);
  color: var(--txt-2);
  font-size: 12px;
  line-height: 1.6;
}
.access-cards { display: flex; flex-direction: column; border-top: 1px solid var(--border-subtle); }
.access-card {
  display: grid; grid-template-columns: 168px minmax(0, 1fr); gap: 16px; align-items: baseline;
  padding: 14px 4px; text-align: left; border: 0; border-bottom: 1px solid var(--border-subtle);
  background: transparent; color: var(--txt); cursor: pointer;
  transition: background 150ms ease;
}
.access-card:hover { background: rgba(255, 255, 255, 0.04); }
.access-card:focus-visible { outline: 2px solid var(--focus); outline-offset: -2px; }
.access-card b { font-size: 13.5px; font-weight: 600; }
.access-card span { color: var(--txt-3); font-size: 12px; line-height: 1.6; }
.row-head, .row-line { display: grid; align-items: center; gap: 8px; }
.batch-row { grid-template-columns: 1.2fr 1.3fr .8fr .7fr auto; }
.ssh-row { grid-template-columns: 1.1fr 1.4fr .55fr .8fr auto; }
.row-head { color: var(--txt-3); font-size: 12px; padding: 0 2px; }
.row-line .cell {
  height: 32px; min-width: 0; padding: 0 10px;
  border: 1px solid var(--line); border-radius: 6px;
  background: var(--panel-2); color: var(--txt); font-size: 12.5px;
}
.row-line .cell:focus { outline: none; border-color: var(--line-hi); }
.row-del {
  height: 32px; padding: 0 10px; border: 1px solid var(--line); border-radius: 6px;
  background: transparent; color: var(--txt-3); font-size: 12px; cursor: pointer;
}
.row-del:hover { color: var(--sev); border-color: var(--sev); }
.resource-cell { display: flex; align-items: center; gap: 10px; font-size: 11.5px; color: var(--txt-3); white-space: nowrap; }
.resource-cell b { font-family: var(--font-mono); font-weight: 560; color: var(--txt); }
.resource-empty { color: var(--sev); font-size: 11.5px; }
.detail-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.detail-head > div { display: flex; flex-direction: column; gap: 4px; }
.detail-head strong { font-size: 15px; font-weight: 600; }
.detail-head .mono { color: var(--txt-3); font-size: 12px; }
.panel {
  display: flex; flex-direction: column; gap: 10px;
  padding: 0 0 16px; border: 0; border-bottom: 1px solid var(--border-subtle);
  background: transparent;
}
.panel:last-child { padding-bottom: 0; border-bottom: 0; }
.panel header { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.panel header strong { font-size: 13px; font-weight: 600; }
.metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px 14px; }
.metrics > div, .kv > div { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.metrics span, .kv span { color: var(--txt-3); font-size: 11.5px; }
.metrics b, .kv b { font-size: 13px; font-weight: 500; overflow-wrap: anywhere; }
.kv { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 14px; }
.process-list { display: flex; flex-direction: column; gap: 6px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.report-tools { display: flex; align-items: flex-end; gap: 10px; }
.report-tools .field { width: 160px; }
.reports { display: flex; flex-direction: column; }
.report-row {
  display: grid; grid-template-columns: 140px 90px 60px 60px minmax(0, 1fr);
  gap: 8px; align-items: center; padding: 7px 0;
  border-top: 1px solid var(--line); font-size: 12px;
}
.report-head { border-top: 0; color: var(--txt-3); font-size: 11.5px; }
.report-row .payload { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pager { display: flex; justify-content: flex-end; gap: 8px; }
@media (max-width: 760px) {
  .metrics, .kv { grid-template-columns: 1fr 1fr; }
  .report-row { grid-template-columns: 120px 80px 50px 50px minmax(0, 1fr); }
}
@media (max-width: 760px) {
  .access-card { grid-template-columns: 1fr; gap: 4px; }
  .batch-row, .ssh-row { grid-template-columns: 1fr 1fr; }
  .row-head { display: none; }
}
@media (max-width: 900px) { .access-guide { grid-template-columns: 1fr; } }
@media (max-width: 640px) { .grid { grid-template-columns: 1fr; } }
</style>
