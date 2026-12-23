import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  buildFreeQueryPayload,
  hydrateFreeQueryForm,
  parseBlockedTables,
  validateFreeQueryForm,
} from '../src/utils/freeQueryPolicy.ts'

const validForm = {
  enabled: true,
  blockedTables: '',
  maxRows: '200',
  timeoutSeconds: '10',
}

test('parseBlockedTables splits commas (ASCII/full-width), newlines and whitespace, dedupes case-insensitively', () => {
  assert.deepEqual(parseBlockedTables('a, b，c\nd\te  '), ['a', 'b', 'c', 'd', 'e'])
  assert.deepEqual(parseBlockedTables('Users, users, PUBLIC.Users, public.users'), ['Users', 'PUBLIC.Users'])
  assert.deepEqual(parseBlockedTables(' audit_log ，, public.secrets\n\n'), ['audit_log', 'public.secrets'])
  assert.deepEqual(parseBlockedTables(''), [])
  assert.deepEqual(parseBlockedTables(' , ，\n '), [])
  assert.deepEqual(parseBlockedTables(null), [])
  assert.deepEqual(parseBlockedTables(undefined), [])
})

test('validateFreeQueryForm accepts bounds 1/500 rows and 1/30 seconds, rejects out-of-range/non-integers', () => {
  assert.equal(validateFreeQueryForm(validForm), '')
  assert.equal(validateFreeQueryForm({ ...validForm, maxRows: '1' }), '')
  assert.equal(validateFreeQueryForm({ ...validForm, maxRows: '500' }), '')
  assert.match(validateFreeQueryForm({ ...validForm, maxRows: '0' }), /行数上限/)
  assert.match(validateFreeQueryForm({ ...validForm, maxRows: '501' }), /行数上限/)
  assert.match(validateFreeQueryForm({ ...validForm, maxRows: '2.5' }), /行数上限/)
  assert.match(validateFreeQueryForm({ ...validForm, maxRows: '' }), /行数上限/)
  assert.match(validateFreeQueryForm({ ...validForm, maxRows: 'abc' }), /行数上限/)
  assert.match(validateFreeQueryForm({ ...validForm, maxRows: '-1' }), /行数上限/)
  assert.equal(validateFreeQueryForm({ ...validForm, timeoutSeconds: '1' }), '')
  assert.equal(validateFreeQueryForm({ ...validForm, timeoutSeconds: '30' }), '')
  assert.match(validateFreeQueryForm({ ...validForm, timeoutSeconds: '0' }), /超时/)
  assert.match(validateFreeQueryForm({ ...validForm, timeoutSeconds: '31' }), /超时/)
  assert.match(validateFreeQueryForm({ ...validForm, timeoutSeconds: '1.5' }), /超时/)
  assert.match(validateFreeQueryForm({ ...validForm, timeoutSeconds: '' }), /超时/)
})

test('validateFreeQueryForm validates blocked table identifiers, length and 200-item cap', () => {
  assert.equal(validateFreeQueryForm({ ...validForm, blockedTables: 'audit_log, public.secrets, _x1' }), '')
  for (const bad of ['bad-name', 'a.b.c', '1abc', '表名', 'public.']) {
    assert.match(validateFreeQueryForm({ ...validForm, blockedTables: `ok_table, ${bad}` }), /格式不正确/, bad)
  }
  assert.match(validateFreeQueryForm({ ...validForm, blockedTables: 'a'.repeat(129) }), /过长/)
  const many = Array.from({ length: 201 }, (_, i) => `t_${i}`).join(',')
  assert.match(validateFreeQueryForm({ ...validForm, blockedTables: many }), /最多 200 项/)
  const max = Array.from({ length: 200 }, (_, i) => `t_${i}`).join(',')
  assert.equal(validateFreeQueryForm({ ...validForm, blockedTables: max }), '')
  // 大小写重复不重复计数：201 项里重复 1 项后为 200 项，仍通过
  assert.equal(validateFreeQueryForm({ ...validForm, blockedTables: `${max},T_0` }), '')
})

test('buildFreeQueryPayload emits exactly the five snake_case fields with integers', () => {
  const payload = buildFreeQueryPayload({
    enabled: true,
    blockedTables: 'Audit_Log，public.secrets, audit_log',
    maxRows: ' 77 ',
    timeoutSeconds: '13',
  }, 5)
  assert.deepEqual(payload, {
    enabled: true,
    blocked_tables: ['Audit_Log', 'public.secrets'],
    max_rows: 77,
    timeout_s: 13,
    expected_revision: 5,
  })
  assert.deepEqual(Object.keys(payload).sort(), [
    'blocked_tables', 'enabled', 'expected_revision', 'max_rows', 'timeout_s',
  ])
  assert.equal(typeof payload.max_rows, 'number')
  assert.equal(typeof payload.timeout_s, 'number')
  assert.equal(Number.isInteger(payload.max_rows), true)
  assert.equal(Number.isInteger(payload.timeout_s), true)

  const off = buildFreeQueryPayload({ ...validForm, enabled: false, blockedTables: '' }, 0)
  assert.deepEqual(off, {
    enabled: false, blocked_tables: [], max_rows: 200, timeout_s: 10, expected_revision: 0,
  })
  assert.throws(() => buildFreeQueryPayload({ ...validForm, maxRows: '501' }, 1), /行数上限/)
  assert.throws(() => buildFreeQueryPayload({ ...validForm, blockedTables: 'bad-name' }, 1), /格式不正确/)
  assert.throws(() => buildFreeQueryPayload(validForm, -1), /修订号/)
})

test('hydrateFreeQueryForm fills defaults for missing/empty DTO fields and echoes saved values', () => {
  assert.deepEqual(hydrateFreeQueryForm(null), {
    enabled: true, blockedTables: '', maxRows: '200', timeoutSeconds: '10',
  })
  assert.deepEqual(hydrateFreeQueryForm({}), {
    enabled: true, blockedTables: '', maxRows: '200', timeoutSeconds: '10',
  })
  assert.deepEqual(hydrateFreeQueryForm({
    enabled: false,
    blocked_tables: ['audit_log', 'public.secrets'],
    max_rows: 500,
    timeout_s: 30,
  }), {
    enabled: false,
    blockedTables: 'audit_log, public.secrets',
    maxRows: '500',
    timeoutSeconds: '30',
  })
  assert.deepEqual(hydrateFreeQueryForm({
    enabled: true, blocked_tables: null, max_rows: null, timeout_s: undefined,
  }), {
    enabled: true, blockedTables: '', maxRows: '200', timeoutSeconds: '10',
  })
  assert.deepEqual(hydrateFreeQueryForm({
    blocked_tables: ['a', '  ', '', 'b'],
  }), {
    enabled: true, blockedTables: 'a, b', maxRows: '200', timeoutSeconds: '10',
  })
})

test('DatasourceConfigModal no longer carries free_query controls; global tab wires the panel', () => {
  const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')
  const modal = read('../src/components/datasource/DatasourceConfigModal.vue')
  for (const banned of ['freeQuery', 'free_query', '自主查询', '禁止访问的表', 'blockedTables', 'freeQueryMaxRows', 'freeQueryTimeout']) {
    assert.equal(modal.includes(banned), false, `modal should not contain ${banned}`)
  }
  // 数据源其他配置仍保留
  for (const kept of ['syncEnabled', 'egressPurpose', 'form.status', 'connectionUrl']) {
    assert.equal(modal.includes(kept), true, `modal should still contain ${kept}`)
  }
  const view = read('../src/views/AssistantConfigView.vue')
  assert.equal(view.includes('全局配置'), true)
  assert.equal(view.includes("tab === 'global'"), true)
  assert.equal(view.includes('FreeQueryPolicyPanel'), true)
  const endpoints = read('../src/api/endpoints.ts')
  assert.equal(endpoints.includes('/api/v1/assistant/free-query-policy'), true)
  assert.equal(endpoints.includes('saveFreeQueryPolicy'), true)
  const labels = read('../src/utils/labels.ts')
  assert.equal(labels.includes("assistant_free_query_policy_updated: '修改智能体自主查询策略'"), true)
})
