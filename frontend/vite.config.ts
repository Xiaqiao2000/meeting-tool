import { fileURLToPath, URL } from 'node:url'
import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig(({ command }) => ({
  base: command === 'build' ? './' : '/',
  plugins: [
    vue(),
    {
      name: 'assistant-manual',
      generateBundle() {
        this.emitFile({
          type: 'asset',
          fileName: 'assets/usage.md',
          source: readFileSync(new URL('./src/content/使用手册.md', import.meta.url))
        })
      }
    }
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url))
    }
  },
  server: {
    host: 'localhost',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8786',
        changeOrigin: false
      }
    }
  },
  preview: {
    host: 'localhost',
    port: 4173,
    proxy: {
      '/api': {
        target: 'http://localhost:8786',
        changeOrigin: false
      }
    }
  }
}))
