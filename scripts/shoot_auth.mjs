#!/usr/bin/env node
/* 认证态 V2 截图：API 登录 → localStorage 注入 token → 截 V2 页面。
 * 复用 taste-skill 的 Chrome 发现与 CDP 模式。 */
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawn, execFileSync } from 'node:child_process';
import http from 'node:http';

const args = process.argv.slice(2);
const opt = (k, d = '') => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const url = opt('--url', 'http://localhost:5173/?ui=v2');
const out = opt('--out', 'shots/v2-auth.png');
const W = parseInt(opt('--w', '1440'));
const H = parseInt(opt('--h', '900'));
const user = opt('--user', 'admin');
const pass = opt('--pass', 'Admin@12345');
const profile = path.join(process.cwd(), '.taste-skill', 'chrome-auth');

function findChrome() {
  const cands = process.env.CHROME_PATH ? [process.env.CHROME_PATH] : [];
  if (process.platform === 'win32') {
    for (const base of ['C:\\Program Files\\Google\\Chrome\\Application',
      'C:\\Program Files (x86)\\Google\\Chrome\\Application',
      'C:\\Program Files (x86)\\Microsoft\\Edge\\Application',
      'C:\\Program Files\\Microsoft\\Edge\\Application']) {
      for (const exe of ['chrome.exe', 'msedge.exe']) {
        const p = path.join(base, exe);
        if (fs.existsSync(p)) cands.push(p);
      }
    }
  } else {
    cands.push('/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/microsoft-edge');
  }
  for (const p of cands) if (fs.existsSync(p)) return p;
  throw new Error('no chrome/edge found');
}

const chromePath = findChrome();
const child = spawn(chromePath, ['--headless=new', `--user-data-dir=${profile}`,
  '--remote-debugging-port=0', '--no-first-run', '--no-default-browser-check',
  '--disable-gpu', 'about:blank']);
const wsFile = path.join(os.tmpdir(), `cdp-port-${Date.now()}.json`);
const t0 = Date.now();
let wsUrl = null;
while (Date.now() - t0 < 15000 && !wsUrl) {
  try {
    const data = execFileSync(chromePath, [], { timeout: 500 }).toString();
  } catch { /* probe via DevToolsActivePort file */ }
  const portFile = path.join(profile, 'DevToolsActivePort');
  if (fs.existsSync(portFile)) {
    wsUrl = `ws://127.0.0.1:${fs.readFileSync(portFile, 'utf8').split('\n')[0]}/devtools/browser`;
    break;
  }
  const until = Date.now() + 300;
  while (Date.now() < until) { /* spin */ }
}
if (!wsUrl) throw new Error('DevToolsActivePort not found');

// 最小 WebSocket 客户端（用 http upgrade 手写太重——借 skill 目录的 chrome-remote-interface？无）
// 改用简单方案：--screenshot 模式 + 先写入 localStorage 的启动页。
// 采用：注入 HTML 到 dev server? 不可。改用 CDP websocket 需要 ws 模块。
console.error('CDP websocket needed — falling back to URL-token flow');
process.exit(3);
