import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

/* ---------------------------------------------------------------------------
   theme-family-remap（构建期）
   把组件 <style> 里的深色主题硬编码字面量，按"色家族"改写为 CSS 变量引用，
   使 body.ui-light 作用域能整体翻转（无需逐处改 46 个文件 400+ 处）。

   映射家族（按出现频率排序，覆盖 95%+）：
   1. 白色高光  rgba(255,255,255,a)  → rgba(var(--hl-rgb), a)        深=白雾 / 浅=墨雾
   2. 旧 mist   rgba(145,168,204,a)  → rgba(var(--acc-rgb), a)        跟随强调色
   3. 旧银线    rgba(187,188,203,a)  → rgba(var(--line-rgb), a)       跟随线色
   4. 纯黑阴影  rgba(0,0,0,a)        → rgba(var(--shade-rgb), a)       深=黑 / 浅=墨蓝
   5. 深色 hex 底（#07xxxx/#0dxxxx/#11xxxx/#13xxxx/#18xxxx/#1axxxx/#22xxxx/#25xxxx/#2bxxxx）
      → var(--ink-surface)  （深=原深色，浅=白色，由主题决定）
      仅替换 background / background-color / gradient 端点里的实底，不动文字色。
--------------------------------------------------------------------------- */

// 深色 hex 底 → 语义面（只在 background 语境替换）
const DARK_HEX_BG = /(#0[0-9a-f]{5}|#1[0-9a-f]{5}|#2[0-9a-f]{5})\b/gi

const FAMILY_MAP: Array<[RegExp, (m: string, a: string) => string]> = [
  [/rgba\(\s*255\s*,\s*255\s*,\s*255\s*,\s*([\d.]+)\s*\)/g,
   (_m, a) => `rgba(var(--hl-rgb), ${a})`],
  [/rgba\(\s*145\s*,\s*168\s*,\s*204\s*,\s*([\d.]+)\s*\)/g,
   (_m, a) => `rgba(var(--acc-rgb), ${a})`],
  [/rgba\(\s*187\s*,\s*188\s*,\s*203\s*,\s*([\d.]+)\s*\)/g,
   (_m, a) => `rgba(var(--line-rgb), ${a})`],
  [/rgba\(\s*0\s*,\s*0\s*,\s*0\s*,\s*([\d.]+)\s*\)/g,
   (_m, a) => `rgba(var(--shade-rgb), ${a})`],
]

function remapCss(css: string): string {
  let out = css
  for (const [re, fn] of FAMILY_MAP) {
    out = out.replace(re, fn)
  }
  // 任意低亮度 rgba（r,g,b 均 < 80）= 深色底 → 语义面（跟随主题翻转）
  out = out.replace(
    /rgba\(\s*(\d{1,2})\s*,\s*(\d{1,2})\s*,\s*(\d{1,2})\s*,\s*([\d.]+)\s*\)/g,
    (all: string, r: string, g: string, b: string, a: string) => {
      const lum = Math.max(Number(r), Number(g), Number(b))
      return lum < 80 ? `rgba(var(--ink-rgb), ${a})` : all
    },
  )
  // 深色 hex 仅在 background 语境替换为语义面
  out = out.replace(
    /(background(?:-color)?\s*:[^;}]*?)(#[0-2][0-9a-f]{5})\b/gi,
    (_all, prefix: string, hex: string) => `${prefix}var(--ink-surface, ${hex})`,
  )
  return out
}

function themeFamilyRemap() {
  return {
    name: 'theme-family-remap',
    enforce: 'post' as const,
    transform(code: string, id: string) {
      if (id.includes('node_modules') || id.split('?')[0].endsWith('/theme-light.css')) return null
      const isStyleModule = /[?&]type=style/.test(id) || id.endsWith('.css')
      const isVue = id.includes('.vue')
      if (!isVue && !isStyleModule) return null
      const mutated = isStyleModule
        ? remapCss(code)
        : code.replace(
            /(<style[^>]*>)([\s\S]*?)(<\/style>)/g,
            (_all, open, body, close) => `${open}${remapCss(body)}${close}`,
          )
      return mutated === code ? null : { code: mutated, map: null }
    },
  }
}

// /api 代理目标：后端本机 http://localhost:8117；在 192.168.27.129 时设
// VITE_API_TARGET=http://192.168.27.129:8117（见 env.example）
const apiTarget = process.env.VITE_API_TARGET ?? 'http://localhost:8117'

export default defineConfig({
  plugins: [vue(), themeFamilyRemap()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: Number(process.env.WEB_PORT ?? 5173),
    // Windows editors may atomically replace Vue files from locked temporary directories.
    watch: { ignored: ['**/*.tmpdir/**', '**/*.tmp'] },
    proxy: {
      // VITE_USE_MOCK=false 时联调真实后端（见 env.example）
      '/api': {
        target: apiTarget,
        changeOrigin: true,
      },
      // 登录页健康指示灯读取真实 /healthz（与 /api 同源代理）
      '/healthz': {
        target: apiTarget,
        changeOrigin: true,
      },
    },
  },
})
