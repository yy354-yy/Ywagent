// Node 22.15+: node --test tests/fileReader.test.mjs
import test from 'node:test'
import assert from 'node:assert/strict'
import { splitLayout, abnormal, fileKind, fragments, resolveLines, validIndex, rowHeight, visibleLines } from '../src/components/chat/fileReader.ts'

test('dock lays out against measured shell, reserving both minima and switching to overlay', () => {
  assert.equal(splitLayout(1406,43,1717).size,605)
  assert.equal(splitLayout(920,70,1280).size,400)
  assert.equal(splitLayout(1100,70,1440).size,580)
  assert.equal(splitLayout(1800,0,2100).size,540)
  assert.equal(splitLayout(1800,100,2100).size,1260)
  for (const [w,v] of [[919,1440],[921,1200],[970,1023],[400,400]]) {
    assert.equal(splitLayout(w,43,v).overlay,true)
  }
  assert.equal(splitLayout(1140,43,1200).overlay,false)
})

test('route by filename when browser omits MIME and avoid decoding office/binary as text', () => {
  for (const [name, kind] of Object.entries({ 'a.PDF': 'pdf', 'a.png': 'image', 'a.LOG.2': 'text',
    'a.ts': 'text', 'a.pptx': 'office', 'a.ofd': 'office', 'a.doc': 'office', 'a.exe': 'unknown' })) {
    assert.equal(fileKind(new File([], name)), kind)
  }
  assert.equal(fileKind(new File([], 'noextension', { type: 'application/pdf' })), 'pdf')
})

test('one-based page and line ranges are exact, never clamped or guessed', () => {
  const lines = ['a', 'b', 'c']
  const locate = (line, endLine) => resolveLines(lines, { nonce: 0, line, endLine, quote: 'a' }, false)
  assert.deepEqual(locate(2, 3), { start: 2, end: 3, message: '' })
  assert.equal(locate(3).end, 3)
  for (const n of [-1, 0, 1.2, 4, NaN, Infinity]) {
    assert.equal(validIndex(n, 3), false)
    assert.equal(locate(n).start, undefined)
    assert.ok(locate(1, n).message)
  }
  assert.equal(locate(2, 1).start, undefined)
})

test('quotes must be unique, including overlapping matches; extracted pages have no original line map', () => {
  const lines = ['aaa', 'b', 'c', 'b']
  const locate = (quote, extracted = false) => resolveLines(lines, { quote, nonce: 1, line: extracted ? 1 : undefined }, extracted)
  assert.deepEqual(locate('b\r\nc'), { start: 2, end: 3, message: '' })
  for (const q of ['aa', 'b', 'missing', ' ']) {
    assert.equal(locate(q).start, undefined)
    assert.ok(locate(q).message)
  }
  assert.equal(locate(undefined, true).start, undefined)
  assert.equal(locate('c', true).start, 3)
  assert.ok(locate('c', true).message)
})

test('large log jumps render a bounded window containing the requested line', () => {
  const lines = Array(500000).fill('INFO')
  lines[432100] = 'ERROR'
  const target = resolveLines(lines, { line: 432101, nonce: 1 }, false)
  const { first, end } = visibleLines((target.start - 1) * rowHeight - 160, 480)
  assert.equal(end - first, 44)
  assert.ok(lines.slice(first, end).some(abnormal))
  assert.equal(visibleLines(0, 480).first, 0)
})

test('log severity and code fragments preserve original text, search is literal', () => {
  for (const log of ['[ERROR]', 'java.lang.RuntimeException', '连接超时', 'WARN: ...']) assert.ok(abnormal(log))
  assert.equal(abnormal('INFO request complete'), false)
  const code = 'const key = "[x]*" // <script>alert(1)</script>'
  assert.ok(fragments(code, '').some(part => part.kind === 'keyword'))
  const parts = fragments(code, '[X]*')
  assert.equal(parts.map(p => p.text).join(''), code)
  assert.deepEqual(parts.filter(p => p.kind === 'match').map(p => p.text), ['[x]*'])
})
