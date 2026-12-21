// Release-only entry point. Keep the normal development and production builds untouched.
import { createHash } from 'node:crypto'
import { readdirSync } from 'node:fs'
import { isAbsolute } from 'node:path'
import { build } from 'vite'

const [outDir, inherited] = process.argv.slice(2)
if (!outDir || !isAbsolute(outDir) || readdirSync(outDir).length ||
    !/^assets\/team-avatars-[\w-]+\.jpg$/.test(inherited)) {
  throw new Error('请通过 r22 构建脚本指定空临时目录和已校验的 r21 资源')
}

await build({
  logLevel: 'error',
  envFile: false,
  plugins: [{
    name: 'r22-scoped-style',
    enforce: 'pre',
    transform(code, id) {
      if (!id.endsWith('/src/views/common/AuditRetentionControl.vue')) return
      // A trailing blank line in the delivered component affects the scoped CSS hash.
      // Restore it in memory only for the exact public source.
      const hash = createHash('sha256').update(code).digest('hex')
      if (hash === '9b7f023961779e048571d1fa7e34bb36498c97b5ff999b59e981be40e577c0b1') {
        return code + '\n'
      }
    }
  }, {
    name: 'r22-inherited-assets',
    enforce: 'post',
    generateBundle(_, bundle) {
      // CSS points to the existing, verified r21 image. Never ship a replacement.
      if (bundle[inherited]?.type !== 'asset') this.error('缺少 r21 头像资源引用')
      delete bundle[inherited]
    }
  }],
  build: {
    outDir,
    emptyOutDir: false,
    rollupOptions: {
      output: {
        assetFileNames(info) {
          return info.name === 'team-avatars.jpg' ? inherited : 'assets/[name]-[hash][extname]'
        }
      }
    }
  }
})
