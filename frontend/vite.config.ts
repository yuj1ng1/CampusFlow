import vue from '@vitejs/plugin-vue'
import { loadEnv } from 'vite'
import { defineConfig } from 'vitest/config'

export default defineConfig(({ mode }) => {
  const { BACKEND_PROXY_TARGET } = loadEnv(mode, process.cwd(), 'BACKEND_PROXY_TARGET')
  const target = BACKEND_PROXY_TARGET || 'http://127.0.0.1:8000'

  return {
    plugins: [vue()],
    build: {
      rollupOptions: {
        output: {
          onlyExplicitManualChunks: true,
          manualChunks(id) {
            if (/[/\\]node_modules[/\\]zrender[/\\]/.test(id)) return 'chart-renderer'
            if (/[/\\]node_modules[/\\]echarts[/\\]/.test(id)) return 'chart-engine'
          },
        },
      },
    },
    server: {
      host: '127.0.0.1',
      proxy: {
        '/api': { target },
        '/health': { target },
      },
    },
    test: { environment: 'jsdom' },
  }
})
