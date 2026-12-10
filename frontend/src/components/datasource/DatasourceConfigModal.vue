<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import BaseModal from '@/components/ui/BaseModal.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import {
  createCredential,
  createDatasource,
  deleteCredential,
  fetchEgressOptions,
  testDatasourceParams,
  updateDatasource,
} from '@/api/endpoints'
import type { DatasourceDto, DatasourceType, EgressOption } from '@/api/types'

type ConnectorKey = 'mysql' | 'kingbase' | 'dameng' | 'postgresql' | 'http' | 'minio'
type Stage = 'connector' | 'connection' | 'review'
interface Connector { key: ConnectorKey; name: string; short: string; detail: string; kind: DatasourceType; port?: string; ready: boolean }

const open = defineModel<boolean>('open', { default: false })
const props = defineProps<{ editing?: DatasourceDto | null }>()
const emit = defineEmits<{ saved: [message: string] }>()

const connectors: Connector[] = [
  { key: 'mysql', name: 'MySQL', short: 'My', detail: '业务库与监控数据', kind: 'TABLE', port: '3306', ready: true },
  { key: 'kingbase', name: '金仓 KingbaseES', short: 'K', detail: '人大金仓数据库', kind: 'TABLE', port: '54321', ready: true },
  { key: 'dameng', name: '达梦数据库', short: 'DM', detail: '达梦关系数据库', kind: 'TABLE', port: '5236', ready: true },
  { key: 'postgresql', name: 'PostgreSQL', short: 'Pg', detail: 'PostgreSQL 兼容数据库', kind: 'TABLE', port: '5432', ready: true },
  { key: 'http', name: 'HTTP API', short: 'API', detail: '标准 JSON 接口', kind: 'HTTP', ready: true },
  { key: 'minio', name: 'MinIO', short: 'S3', detail: '对象存储（MinIO / S3）', kind: 'OBJECT', port: '9000', ready: true },
]

const stage = ref<Stage>('connector')
const error = ref('')
const saving = ref(false)
const testing = ref(false)
const testResult = ref<{ ok: boolean; text: string } | null>(null)
const egressOptions = ref<EgressOption[]>([])
const egressNotice = ref('')
const form = reactive({
  connector: 'mysql' as ConnectorKey, name: '', mode: 'fields' as 'fields' | 'url',
  connectionUrl: '', host: '', port: '3306', database: '', username: '', password: '',
  credentialRef: '', credentialName: '', httpUrl: '', rowPath: 'items', egressPurpose: 'DATASOURCE',
  objectEndpoint: '', objectBucket: '', objectAccessKey: '',
  status: 'ACTIVE' as 'ACTIVE' | 'DISABLED', syncEnabled: false, syncTable: '',
  cursorFields: 'updated_at,id', pageSize: '200', syncPrefix: '',
  freeQueryEnabled: false, blockedTables: '', freeQueryMaxRows: '200', freeQueryTimeout: '10',
})

const selected = computed(() => connectors.find((item) => item.key === form.connector)!)
const isHttp = computed(() => form.connector === 'http')
const isObject = computed(() => form.connector === 'minio')

/* ---------- 出站策略（中文选项由后端下发，默认「允许出站」） ---------- */
const currentPolicy = computed(
  () => egressOptions.value.find((item) => item.value === form.egressPurpose) ?? null,
)
const policyNetworks = computed(() => currentPolicy.value?.privateNetworks ?? [])

function ipv4ToInt(ip: string): number | null {
  const parts = ip.split('.')
  if (parts.length !== 4) return null
  let value = 0
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null
    const byte = Number(part)
    if (byte > 255) return null
    value = value * 256 + byte
  }
  return value
}

function inCidr(ip: string, cidr: string): boolean {
  const [network, bitsRaw] = cidr.split('/')
  const ipInt = ipv4ToInt(ip)
  const netInt = network ? ipv4ToInt(network) : null
  const bits = bitsRaw === undefined ? 32 : Number(bitsRaw)
  if (ipInt == null || netInt == null || !Number.isInteger(bits) || bits < 0 || bits > 32) return false
  if (bits === 0) return true
  const mask = bits === 32 ? 0xffffffff : (0xffffffff << (32 - bits)) >>> 0
  return (ipInt & mask) === (netInt & mask)
}

function isPrivateIpv4(ip: string): boolean {
  return ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8', '169.254.0.0/16']
    .some((cidr) => inCidr(ip, cidr))
}

function hostOfUrl(raw: string): string {
  try { return new URL(raw.trim()).hostname } catch { return '' }
}

/** 待连目标主机：数据库用服务器地址，HTTP/对象存储从地址里提取。 */
const targetHost = computed(() => {
  if (isHttp.value) return hostOfUrl(form.httpUrl)
  if (isObject.value) return hostOfUrl(form.objectEndpoint)
  return form.host.trim()
})

/** 就地解释「为什么可能连不上」：只对 IPv4 字面量做判断，域名交由后端解析。 */
const targetEgressWarning = computed(() => {
  const host = targetHost.value
  const policy = currentPolicy.value
  if (!policy || !host || ipv4ToInt(host) == null) return ''
  if (!isPrivateIpv4(host)) return ''
  if (policyNetworks.value.some((cidr) => inCidr(host, cidr))) return ''
  if (policy.publicOnly) {
    return `目标 ${host} 属于内网地址，当前策略「${policy.label}」只放行公网，连接测试一定失败。请改选「允许出站（默认）」。`
  }
  return `目标 ${host} 属于内网地址，但「${policy.label}」未放行该网段（当前放行：${policyNetworks.value.join('、') || '无'}），连接测试会被出站策略拒绝。请联系管理员把该网段加入白名单。`
})

async function loadEgressOptions(): Promise<void> {
  try {
    egressOptions.value = await fetchEgressOptions()
    egressNotice.value = ''
  } catch (reason) {
    egressOptions.value = [{
      value: 'DATASOURCE', label: '允许出站（默认）', description: '出站策略列表读取失败，暂用默认策略。',
      privateNetworks: [], publicOnly: false, isDefault: true,
    }]
    egressNotice.value = reason instanceof Error ? reason.message : '出站策略列表读取失败'
  }
  if (!egressOptions.value.some((item) => item.value === form.egressPurpose)) {
    form.egressPurpose = egressOptions.value.find((item) => item.isDefault)?.value
      ?? egressOptions.value[0]?.value ?? 'DATASOURCE'
  }
}

function connectorOf(row: DatasourceDto): ConnectorKey {
  if (row.type === 'HTTP') return 'http'
  if (row.type === 'OBJECT') return 'minio'
  const driver = String(row.paramsJson?.driver ?? 'postgresql').toLowerCase()
  return connectors.some((item) => item.key === driver) ? driver as ConnectorKey : 'postgresql'
}

function reset(): void {
  Object.assign(form, {
    connector: 'mysql', name: '', mode: 'fields', connectionUrl: '', host: '', port: '3306',
    database: '', username: '', password: '', credentialRef: '', credentialName: '',
    httpUrl: '', rowPath: 'items', egressPurpose: 'DATASOURCE',
    objectEndpoint: '', objectBucket: '', objectAccessKey: '',
    status: 'ACTIVE', syncEnabled: false, syncTable: '',
    cursorFields: 'updated_at,id', pageSize: '200', syncPrefix: '',
    freeQueryEnabled: false, blockedTables: '', freeQueryMaxRows: '200', freeQueryTimeout: '10',
  })
  error.value = ''
  testResult.value = null
  stage.value = 'connector'
}

function populate(row: DatasourceDto): void {
  reset()
  const params = row.paramsJson ?? {}
  form.connector = connectorOf(row)
  form.name = row.name
  form.host = String(params.host ?? '')
  form.port = String(params.port ?? selected.value.port ?? '')
  form.database = String(params.database ?? params.dbname ?? '')
  form.username = String(params.user ?? '')
  form.credentialRef = row.credentialRef == null ? '' : String(row.credentialRef)
  form.httpUrl = String(params.url ?? '')
  /* params_json 经 client 的 snake→camel 映射，这里两种写法都兼容：
   * 只读 snake 会把已有配置读成默认值，保存时就被悄悄覆盖。 */
  form.rowPath = String(params.rowPath ?? params.row_path ?? 'items')
  form.objectEndpoint = String(params.endpoint ?? '')
  form.objectBucket = String(params.bucket ?? '')
  form.objectAccessKey = String(params.accessKey ?? params.access_key ?? '')
  form.egressPurpose = row.egressPurpose || 'DATASOURCE'
  form.status = row.status
  const sync = (params.sync ?? {}) as Record<string, unknown>
  const syncFields = sync.cursorFields ?? sync.cursor_fields
  const syncPage = sync.pageSize ?? sync.page_size
  form.syncEnabled = Object.keys(sync).length > 0
  form.syncTable = String(sync.table ?? '')
  form.cursorFields = Array.isArray(syncFields) ? syncFields.join(',') : 'updated_at,id'
  form.pageSize = String(syncPage ?? 200)
  form.syncPrefix = String(sync.prefix ?? '')
  const fq = (params.freeQuery ?? params.free_query ?? {}) as Record<string, unknown>
  const fqBlocked = fq.blockedTables ?? fq.blocked_tables
  const fqMaxRows = fq.maxRows ?? fq.max_rows
  const fqTimeout = fq.timeoutS ?? fq.timeout_s
  form.freeQueryEnabled = fq.enabled === true
  form.blockedTables = Array.isArray(fqBlocked) ? fqBlocked.join(', ') : ''
  form.freeQueryMaxRows = String(fqMaxRows ?? 200)
  form.freeQueryTimeout = String(fqTimeout ?? 10)
  stage.value = 'connection'
}

watch(open, async (value) => {
  if (!value) return
  if (props.editing) populate(props.editing)
  else reset()
  await loadEgressOptions()
})

/* 连接参数一旦修改，旧的测试结论不再可信 */
watch(
  () => [
    form.connector, form.host, form.port, form.database, form.username,
    form.password, form.httpUrl, form.rowPath, form.egressPurpose,
    form.objectEndpoint, form.objectBucket, form.objectAccessKey,
  ],
  () => { testResult.value = null },
)

function choose(item: Connector): void {
  if (!item.ready) return
  form.connector = item.key
  form.port = item.port ?? ''
  error.value = ''
}

function parseUrl(): void {
  error.value = ''
  try {
    const parsed = new URL(form.connectionUrl.trim())
    if (parsed.password) {
      error.value = '连接 URL 不能包含明文密码，请在“登录密码”中填写，由密钥库加密保存'
      return
    }
    form.host = parsed.hostname
    form.port = parsed.port || selected.value.port || ''
    form.database = decodeURIComponent(parsed.pathname.replace(/^\//, ''))
    form.username = decodeURIComponent(parsed.username)
  } catch {
    error.value = '连接 URL 格式不正确，例如 mysql://user@db.example.com:3306/orders'
  }
}

/** 连接字段校验：不要求名称，供“连接测试”在保存前独立使用。 */
function validConnection(): boolean {
  error.value = ''
  if (isHttp.value) {
    try { new URL(form.httpUrl) } catch { error.value = '请填写完整的 HTTP 或 HTTPS 地址'; return false }
    return true
  }
  if (isObject.value) {
    if (!form.objectEndpoint.trim()) {
      error.value = '请填写对象存储 Endpoint，例如 http://minio.example.com:9000'
      return false
    }
    try { new URL(form.objectEndpoint) } catch {
      error.value = 'Endpoint 必须是完整的 HTTP 或 HTTPS 地址'
      return false
    }
    return true
  }
  if (form.mode === 'url' && form.connectionUrl.trim()) parseUrl()
  if (error.value) return false
  if (!form.host.trim() || !form.port.trim() || !form.database.trim() || !form.username.trim()) {
    error.value = '服务器地址、端口、数据库名称和登录账号均为必填项'
    return false
  }
  if (!/^\d+$/.test(form.port) || Number(form.port) < 1 || Number(form.port) > 65535) {
    error.value = '端口必须是 1–65535 之间的数字'
    return false
  }
  return true
}

function valid(): boolean {
  if (!validConnection()) return false
  if (!form.name.trim()) { error.value = '请填写数据源名称'; return false }
  if (!isHttp.value && !isObject.value && form.freeQueryEnabled) {
    const rows = Number(form.freeQueryMaxRows)
    const timeout = Number(form.freeQueryTimeout)
    if (!Number.isInteger(rows) || rows < 1 || rows > 500) {
      error.value = '自主查询行数上限必须是 1–500 之间的整数'; return false
    }
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 30) {
      error.value = '自主查询超时必须是 1–30 秒之间的整数'; return false
    }
    const bad = form.blockedTables.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean)
      .find((item) => !/^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$/.test(item))
    if (bad) {
      error.value = `禁止访问的表「${bad}」格式不正确，应写成 table 或 schema.table`; return false
    }
  }
  return true
}

function next(): void {
  if (stage.value === 'connector') stage.value = 'connection'
  else if (valid()) stage.value = 'review'
}

function params(): Record<string, unknown> {
  /* 对象存储没有表：游标固定 last_modified+name，前缀可选 */
  const objectSync = {
    cursor_fields: ['last_modified', 'name'],
    page_size: Math.max(1, Number(form.pageSize) || 200),
    ...(form.syncPrefix.trim() ? { prefix: form.syncPrefix.trim() } : {}),
  }
  const sync = isObject.value ? objectSync : form.syncEnabled ? {
    cursor_fields: form.cursorFields.split(',').map((item) => item.trim()).filter(Boolean),
    page_size: Math.max(1, Number(form.pageSize) || 200),
    ...(isHttp.value ? { row_path: form.rowPath.trim() || 'items' } : { table: form.syncTable.trim() }),
  } : undefined
  const freeQuery = form.freeQueryEnabled && !isHttp.value && !isObject.value ? {
    enabled: true,
    blocked_tables: form.blockedTables.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean),
    max_rows: Math.max(1, Math.min(500, Number(form.freeQueryMaxRows) || 200)),
    timeout_s: Math.max(1, Math.min(30, Number(form.freeQueryTimeout) || 10)),
  } : undefined
  if (isHttp.value) return { url: form.httpUrl.trim(), row_path: form.rowPath.trim() || 'items', ...(sync ? { sync } : {}) }
  if (isObject.value) {
    return {
      endpoint: form.objectEndpoint.trim(),
      ...(form.objectBucket.trim() ? { bucket: form.objectBucket.trim() } : {}),
      ...(form.objectAccessKey.trim() ? { access_key: form.objectAccessKey.trim() } : {}),
      ...(sync ? { sync } : {}),
    }
  }
  return {
    driver: form.connector, host: form.host.trim(), port: Number(form.port),
    database: form.database.trim(), user: form.username.trim(),
    ...(sync ? { sync } : {}), ...(freeQuery ? { free_query: freeQuery } : {}),
  }
}

/** 密码只在内存中短暂存在：转交密钥库后仅保留 credential_id。 */
function credentialType(): 'S3_SECRET' | 'HTTP_TOKEN' | 'DB_PASSWORD' {
  return isObject.value ? 'S3_SECRET' : isHttp.value ? 'HTTP_TOKEN' : 'DB_PASSWORD'
}

async function ensureCredential(previous: number | null): Promise<{ ref: number | null; created: number | null }> {
  const secret = form.password.trim()
  if (!secret) return { ref: previous, created: null }
  const result = await createCredential({
    name: `${form.name.trim() || '数据源'} 密码`.slice(0, 128),
    secret,
    credType: credentialType(),
    ownerModule: 'datasource',
  })
  return { ref: result.credentialId, created: result.credentialId }
}

/** 独立连接测试：不保存数据源；带密码时临时新建凭据，测完立即删除。 */
async function runTest(): Promise<void> {
  testResult.value = null
  if (!validConnection()) { stage.value = 'connection'; return }
  testing.value = true
  let tempCredential: number | null = null
  try {
    let credentialRef = form.credentialRef ? Number(form.credentialRef) : null
    if (form.password.trim()) {
      const temp = await createCredential({
        name: `${form.name.trim() || '数据源'} 测试凭据`.slice(0, 128),
        secret: form.password.trim(),
        credType: credentialType(),
        ownerModule: 'datasource',
      })
      tempCredential = temp.credentialId
      credentialRef = tempCredential
    }
    const probe = await testDatasourceParams({
      type: selected.value.kind,
      paramsJson: params(),
      credentialRef,
      egressPurpose: form.egressPurpose,
    })
    if (probe.ok) {
      testResult.value = { ok: true, text: `连接成功（${probe.latencyMs} ms）` }
    } else {
      const base = probe.message.startsWith('连接失败')
        ? probe.message
        : `连接失败：${probe.message}`
      // 出站策略拒绝的统一文案本身不解释原因，这里补上「为什么」与下一步动作
      const deniedByPolicy = probe.message.includes('目标不可达或不被允许') && targetEgressWarning.value
      testResult.value = { ok: false, text: deniedByPolicy ? `${base}。${targetEgressWarning.value}` : base }
    }
  } catch (reason) {
    testResult.value = {
      ok: false,
      text: reason instanceof Error ? reason.message : '连接测试未通过',
    }
  } finally {
    if (tempCredential) {
      try { await deleteCredential(tempCredential) } catch { /* 临时凭据清理失败不影响结果 */ }
    }
    testing.value = false
  }
}

async function save(): Promise<void> {
  if (!valid()) { stage.value = 'connection'; return }
  saving.value = true
  error.value = ''
  let created: number | null = null
  let persisted = false
  try {
    const previous = form.credentialRef ? Number(form.credentialRef) : null
    const credential = await ensureCredential(previous)
    created = credential.created
    const credentialRef = credential.ref

    if (props.editing) {
      await updateDatasource(props.editing.datasourceId, {
        name: form.name.trim(), paramsJson: params(), credentialRef,
        egressPurpose: form.egressPurpose, status: form.status,
        expectedRevision: props.editing.revision,
      })
    } else {
      await createDatasource({
        name: form.name.trim(), type: selected.value.kind,
        paramsJson: params(), credentialRef, egressPurpose: form.egressPurpose,
      })
    }
    persisted = true
    emit('saved', `${form.name} 已保存`)
    open.value = false
  } catch (reason) {
    if (created && !persisted) {
      try { await deleteCredential(created) } catch { /* 清理失败不影响提示 */ }
    }
    error.value = reason instanceof Error ? reason.message : '保存失败'
  } finally { saving.value = false }
}
</script>

<template>
  <BaseModal v-model:open="open" :title="editing ? `配置数据源 · ${editing.name}` : '新建数据源'" description="选择连接器，填写连接信息并完成验证" :width="920">
    <div class="wizard">
      <nav class="steps" aria-label="配置步骤">
        <button :class="{ active: stage === 'connector', done: stage !== 'connector' }" @click="stage = 'connector'"><span>1</span><b>选择类型</b><small>数据库或接口</small></button>
        <button :class="{ active: stage === 'connection', done: stage === 'review' }" @click="stage = 'connection'"><span>2</span><b>连接配置</b><small>地址与凭据</small></button>
        <button :class="{ active: stage === 'review' }" @click="valid() && (stage = 'review')"><span>3</span><b>确认并保存</b><small>检查配置</small></button>
      </nav>

      <section class="content">
        <template v-if="stage === 'connector'">
          <header><h3>选择数据源类型</h3><p>连接器决定后续字段和验证方式</p></header>
          <div class="connector-grid">
            <button v-for="item in connectors" :key="item.key" type="button" :disabled="!item.ready" :class="['connector', { selected: form.connector === item.key }]" @click="choose(item)">
              <span :class="['logo', `logo--${item.key}`]">{{ item.short }}</span>
              <span class="copy"><b>{{ item.name }}</b><small>{{ item.detail }}</small></span>
              <span v-if="!item.ready" class="pending">待接入</span>
              <AppIcon v-else-if="form.connector === item.key" name="check" :size="16" />
            </button>
          </div>
          <div class="note"><AppIcon name="server" :size="16" /><span>数据库、HTTP 接口与 MinIO / S3 对象存储均支持保存连接；密码、密钥只写入后端密钥库</span></div>
        </template>

        <template v-else-if="stage === 'connection'">
          <header><h3>{{ selected.name }} 连接配置</h3><p>敏感凭据由后端密钥库托管，不写入连接参数或日志</p></header>
          <div class="form-grid"><BaseInput v-model="form.name" label="数据源名称" placeholder="如：生产订单库" /><label v-if="editing" class="field"><span>运行状态</span><select v-model="form.status"><option value="ACTIVE">启用</option><option value="DISABLED">停用</option></select></label></div>

          <template v-if="!isHttp && !isObject">
            <div class="mode"><button :class="{ active: form.mode === 'fields' }" @click="form.mode = 'fields'">分项填写</button><button :class="{ active: form.mode === 'url' }" @click="form.mode = 'url'">连接 URL</button></div>
            <div v-if="form.mode === 'url'" class="url-box"><BaseInput v-model="form.connectionUrl" label="连接 URL" :placeholder="`${form.connector}://user@db.example.com:${selected.port}/database`" /><BaseButton @click="parseUrl">解析地址</BaseButton><p>URL 不允许包含明文密码，解析后会拆分为安全连接字段</p></div>
            <div class="form-grid connection-fields">
              <BaseInput v-model="form.host" label="服务器地址" placeholder="192.168.1.10 或 db.example.com" />
              <BaseInput v-model="form.port" label="端口" :placeholder="selected.port" />
              <BaseInput v-model="form.database" label="数据库名称" placeholder="请输入数据库或模式名称" />
              <BaseInput v-model="form.username" label="登录账号" placeholder="只读账号" autocomplete="username" />
              <BaseInput v-model="form.password" type="password" :label="editing ? '登录密码（留空不修改）' : '登录密码'" placeholder="填写后写入后端密钥库" autocomplete="new-password" />
              <label class="field">
                <span>出站策略</span>
                <select v-model="form.egressPurpose">
                  <option v-for="item in egressOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
                </select>
                <small class="field-hint">{{ currentPolicy?.description }}</small>
              </label>
            </div>
            <div class="note"><AppIcon name="key" :size="16" /><div><b>密码由密钥库加密保存</b><p>提交时自动调用密钥库接口，仅在数据库中保存 AES-256-GCM 密文；连接参数与日志中不会出现明文{{ form.credentialRef ? `，当前已绑定密钥库 #${form.credentialRef}` : '' }}。</p></div></div>
          </template>
          <template v-else-if="isObject">
            <div class="form-grid connection-fields">
              <div class="wide"><BaseInput v-model="form.objectEndpoint" label="Endpoint" placeholder="http://minio.example.com:9000" /></div>
              <BaseInput v-model="form.objectBucket" label="存储桶（可选）" placeholder="留空则只验证账号连通性" />
              <BaseInput v-model="form.objectAccessKey" label="Access Key" placeholder="访问密钥 ID（非密文）" />
              <BaseInput v-model="form.password" type="password" :label="editing ? 'Secret Key（留空不修改）' : 'Secret Key'" placeholder="填写后写入后端密钥库" autocomplete="new-password" />
              <label class="field">
                <span>出站策略</span>
                <select v-model="form.egressPurpose">
                  <option v-for="item in egressOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
                </select>
                <small class="field-hint">{{ currentPolicy?.description }}</small>
              </label>
            </div>
            <div class="note"><AppIcon name="key" :size="16" /><div><b>Secret Key 由密钥库托管</b><p>Access Key 作为连接参数保存；Secret Key 写入密钥库密文，仅在建连时于内存中解密。</p></div></div>
          </template>
          <template v-else>
            <div class="form-grid http-fields"><div class="wide"><BaseInput v-model="form.httpUrl" label="接口地址" placeholder="https://api.example.com/v1/items" /></div><BaseInput v-model="form.rowPath" label="数据列表路径" placeholder="items" /><BaseInput v-model="form.password" type="password" :label="editing ? '鉴权 Token（留空不修改）' : '鉴权 Token（可选）'" placeholder="填写后写入后端密钥库" autocomplete="new-password" /><label class="field"><span>出站策略</span><select v-model="form.egressPurpose"><option v-for="item in egressOptions" :key="item.value" :value="item.value">{{ item.label }}</option></select><small class="field-hint">{{ currentPolicy?.description }}</small></label></div>
          </template>

          <p v-if="targetEgressWarning" class="egress-warn" role="alert"><AppIcon name="alert" :size="15" /><span>{{ targetEgressWarning }}</span></p>
          <p v-else-if="egressNotice" class="egress-notice">出站策略列表读取失败（{{ egressNotice }}），已使用默认策略。</p>

          <details v-if="!isObject" class="advanced"><summary>增量同步设置</summary><label class="check"><input v-model="form.syncEnabled" type="checkbox" />启用增量同步</label><div v-if="form.syncEnabled" class="form-grid advanced-fields"><BaseInput v-if="!isHttp" v-model="form.syncTable" label="同步表名" placeholder="orders" /><BaseInput v-model="form.cursorFields" label="游标字段" placeholder="updated_at,id" /><BaseInput v-model="form.pageSize" label="每批数量" placeholder="200" /></div></details>
          <details v-if="isObject" class="advanced">
            <summary>增量同步设置</summary>
            <p class="field-hint">对象存储按「最后修改时间 + 文件名」推进游标，不需要填表名；可用前缀限定目录。</p>
            <div class="form-grid advanced-fields">
              <BaseInput v-model="form.syncPrefix" label="对象前缀（可空）" placeholder="如：incoming/2026-12/" />
              <BaseInput v-model="form.pageSize" label="每批数量" placeholder="200" />
            </div>
          </details>
          <details v-if="!isHttp && !isObject" class="advanced">
            <summary>智能体自主查询（只读）</summary>
            <label class="check"><input v-model="form.freeQueryEnabled" type="checkbox" />允许智能体自主查询该库</label>
            <p class="field-hint">开启后智能体可先查看表清单与字段，再执行单条只读 SELECT。服务端强制只读、禁止系统表，并按下面上限截断。</p>
            <div v-if="form.freeQueryEnabled" class="form-grid advanced-fields">
              <BaseInput v-model="form.freeQueryMaxRows" label="行数上限" placeholder="200（最大 500）" />
              <BaseInput v-model="form.freeQueryTimeout" label="超时（秒）" placeholder="10（最大 30）" />
              <label class="field wide"><span>禁止访问的表（可选）</span><textarea v-model="form.blockedTables" rows="2" placeholder="users, public.credentials"></textarea><small class="field-hint">逗号或换行分隔，支持 table 或 schema.table；建议把账号、凭据、审计等敏感表列进来。</small></label>
            </div>
          </details>
        </template>

        <template v-else>
          <header><h3>确认连接配置</h3><p>保存前检查目标地址和凭据引用</p></header>
          <div class="review">
            <div class="review-title"><span :class="['logo', `logo--${form.connector}`]">{{ selected.short }}</span><span><b>{{ form.name }}</b><small>{{ selected.name }}</small></span></div>
            <dl>
              <template v-if="isHttp"><dt>接口地址</dt><dd class="mono">{{ form.httpUrl }}</dd><dt>数据路径</dt><dd>{{ form.rowPath || 'items' }}</dd></template>
              <template v-else-if="isObject"><dt>Endpoint</dt><dd class="mono">{{ form.objectEndpoint }}</dd><dt>存储桶</dt><dd>{{ form.objectBucket || '不指定（仅验证账号）' }}</dd><dt>Access Key</dt><dd>{{ form.objectAccessKey || '匿名访问' }}</dd></template>
              <template v-else><dt>连接地址</dt><dd class="mono">{{ form.host }}:{{ form.port }}/{{ form.database }}</dd><dt>登录账号</dt><dd>{{ form.username }}</dd></template>
              <dt>凭据</dt><dd>{{ form.password.trim() ? '将新建密钥库凭据' : form.credentialRef ? `密钥库 #${form.credentialRef}` : '未配置' }}</dd>
              <dt>出站策略</dt><dd>{{ currentPolicy?.label || '允许出站（默认）' }}{{ policyNetworks.length ? `（放行 ${policyNetworks.join('、')}）` : '' }}</dd>
              <dt v-if="!isObject">增量同步</dt><dd v-if="!isObject">{{ form.syncEnabled ? '已启用' : '未启用' }}</dd>
              <dt v-if="!isHttp && !isObject">智能体自主查询</dt><dd v-if="!isHttp && !isObject">{{ form.freeQueryEnabled ? `已开启（上限 ${form.freeQueryMaxRows} 行 / ${form.freeQueryTimeout} 秒）` : '未开启' }}</dd>
            </dl>
          </div>
          <div class="note test-note"><span class="status-dot" /><div><b>先测试，再保存</b><p>“连接测试”会用当前参数发起真实探测，但不会保存数据源；为测试临时新建的凭据会在测试结束后自动删除。“保存”只负责落库。</p></div></div>
        </template>
        <div v-if="stage !== 'connector'" class="test-bar">
          <BaseButton :loading="testing" @click="runTest">连接测试</BaseButton>
          <span v-if="testResult" :class="['test-result', { ok: testResult.ok }]">{{ testResult.text }}</span>
          <span v-else class="test-hint">只探测连通性，不保存数据源</span>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </section>
    </div>
    <template #footer>
      <BaseButton @click="open = false">取消</BaseButton>
      <BaseButton v-if="stage === 'connector'" type="primary" :disabled="!selected.ready" @click="next">下一步</BaseButton>
      <template v-else>
        <BaseButton v-if="stage === 'connection'" @click="stage = 'connector'">上一步</BaseButton>
        <BaseButton v-else @click="stage = 'connection'">返回修改</BaseButton>
        <BaseButton :loading="testing" @click="runTest">连接测试</BaseButton>
        <BaseButton v-if="stage === 'connection'" type="primary" :disabled="!selected.ready" @click="next">下一步</BaseButton>
        <BaseButton v-else type="primary" :loading="saving" @click="save">保存</BaseButton>
      </template>
    </template>
  </BaseModal>
</template>

<style scoped>
.wizard { min-height: 500px; display: grid; grid-template-columns: 176px minmax(0, 1fr); gap: 24px; }
.steps { padding-right: 20px; border-right: 1px solid var(--line); }
.steps button { width: 100%; min-height: 68px; display: grid; grid-template-columns: 28px 1fr; grid-template-rows: 24px 20px; align-items: center; padding: 8px; border: 0; border-radius: 10px; background: transparent; color: var(--txt-3); text-align: left; cursor: pointer; }
.steps button:hover { background: var(--panel-2); }.steps button.active { background: var(--active); color: var(--txt); }
.steps button span { grid-row: 1 / 3; width: 24px; height: 24px; display: grid; place-items: center; border: 1px solid var(--line-hi); border-radius: 50%; font: 11px var(--font-mono); }
.steps button.active span { border-color: var(--acc); background: var(--acc); color: #0e1117; }.steps button.done span { border-color: var(--ok); color: var(--ok); }
.steps b { font-size: 12.5px; font-weight: 500; }.steps small { font-size: 11px; color: var(--txt-3); }
.content > header { margin-bottom: 20px; }.content h3 { font-size: 16px; font-weight: 500; }.content header p { margin-top: 4px; color: var(--txt-3); font-size: 12.5px; }
.connector-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.connector { min-height: 80px; display: flex; align-items: center; gap: 12px; padding: 16px; border: 1px solid var(--line); border-radius: 12px; background: var(--panel-2); color: var(--txt-2); text-align: left; cursor: pointer; transition: border-color 150ms ease, background 150ms ease; }
.connector:hover:not(:disabled) { border-color: var(--line-hi); background: var(--raised); }.connector.selected { border-color: rgba(102,163,255,.55); background: var(--acc-12); color: var(--acc); }.connector:disabled { cursor: not-allowed; opacity: .5; }
.logo { width: 44px; height: 44px; display: grid; place-items: center; flex: none; border: 1px solid var(--line-hi); border-radius: 10px; background: var(--raised); font: 500 13px var(--font-mono); }.logo--mysql { color: #62a9d5; }.logo--kingbase { color: #df746d; }.logo--dameng { color: #e59b55; }.logo--postgresql { color: #7fa6d8; }.logo--http { color: #62b890; }.logo--minio { color: #e06b78; }
.copy { flex: 1; display: flex; flex-direction: column; }.copy b, .review-title b { color: var(--txt); font-size: 13px; font-weight: 500; }.copy small, .review-title small { margin-top: 3px; color: var(--txt-3); font-size: 11.5px; }.pending { color: var(--warn); font-size: 11px; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }.connection-fields, .http-fields { margin-top: 16px; }.wide { grid-column: 1 / -1; }
.field { display: flex; flex-direction: column; gap: 4px; color: var(--txt-2); font-size: 12px; }.field select { height: 32px; padding: 0 10px; border: 1px solid var(--line); border-radius: 6px; background: var(--panel-2); color: var(--txt); }
.field textarea { min-height: 56px; padding: 8px 10px; border: 1px solid var(--line); border-radius: 6px; background: var(--panel-2); color: var(--txt); resize: vertical; font: inherit; }
.field-hint { color: var(--txt-3); font-size: 11px; line-height: 1.5; }
.egress-warn { display: flex; align-items: flex-start; gap: 8px; margin-top: 16px; padding: 10px 12px; border: 1px solid rgba(242,187,90,.35); border-radius: 8px; background: rgba(242,187,90,.08); color: var(--warn); font-size: 12px; line-height: 1.6; }
.egress-warn svg { margin-top: 2px; flex: none; }
.egress-notice { margin-top: 12px; color: var(--txt-3); font-size: 11.5px; }
.mode { width: max-content; display: flex; gap: 2px; margin: 20px 0 4px; padding: 3px; border: 1px solid var(--line); border-radius: 9px; background: var(--sidebar); }.mode button { height: 28px; padding: 0 12px; border: 0; border-radius: 6px; background: transparent; color: var(--txt-3); font-size: 12px; cursor: pointer; }.mode button.active { background: var(--active); color: var(--txt); }
.url-box { display: grid; grid-template-columns: 1fr auto; align-items: end; gap: 8px; margin: 12px 0 16px; padding: 12px; border: 1px solid var(--line); border-radius: 10px; }.url-box p { grid-column: 1 / -1; color: var(--txt-3); font-size: 11.5px; }
.note { display: flex; align-items: flex-start; gap: 12px; margin-top: 16px; padding: 12px 14px; border: 1px solid var(--line); border-radius: 10px; background: var(--sidebar); color: var(--txt-2); font-size: 12px; line-height: 1.6; }.note b { display: block; color: var(--txt-strong); font-weight: 500; }.note p { color: var(--txt-3); }
.advanced { margin-top: 16px; padding-top: 16px; border-top: 1px solid var(--line); }.advanced summary { color: var(--txt-2); font-size: 12.5px; cursor: pointer; }.check { display: flex; align-items: center; gap: 8px; margin-top: 12px; color: var(--txt-2); font-size: 12.5px; }.check input { accent-color: var(--acc); }.advanced-fields { margin-top: 12px; }
.review { padding: 20px; border: 1px solid var(--line-hi); border-radius: 12px; background: var(--panel-2); }.review-title { display: flex; align-items: center; gap: 12px; padding-bottom: 16px; border-bottom: 1px solid var(--line); }.review-title > span:last-child { display: flex; flex-direction: column; }.review dl { display: grid; grid-template-columns: 112px 1fr; gap: 12px 20px; margin-top: 16px; font-size: 12.5px; }.review dt { color: var(--txt-3); }.review dd { min-width: 0; overflow-wrap: anywhere; color: var(--txt-strong); }
.status-dot { width: 8px; height: 8px; margin-top: 5px; flex: none; border-radius: 50%; background: var(--ok); box-shadow: 0 0 0 3px var(--ok-bg); }.error { margin-top: 16px; padding: 10px 12px; border: 1px solid rgba(242,119,122,.25); border-radius: 8px; background: var(--sev-bg); color: var(--sev); font-size: 12px; }
.test-bar { display: flex; align-items: center; gap: 12px; margin-top: 16px; flex-wrap: wrap; }.test-result { font-size: 12px; color: var(--sev); }.test-result.ok { color: var(--ok); }.test-hint { color: var(--txt-3); font-size: 11.5px; }
@media (max-width: 760px) { .wizard { grid-template-columns: 1fr; }.steps { display: flex; padding: 0 0 12px; border-right: 0; border-bottom: 1px solid var(--line); }.steps button { min-height: 52px; grid-template-columns: 24px 1fr; }.steps small { display: none; }.connector-grid, .form-grid { grid-template-columns: 1fr; } }
</style>
