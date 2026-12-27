import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

// Node's process (no @types/node in this project).
declare const process: { env: Record<string, string | undefined> }

export default defineConfig({
  plugins: [tailwindcss(), vue()],
  server: {
    port: Number(process.env.RESUMATE_UI_PORT || 5173),
    strictPort: true,
    proxy: {
      '/api': {
        // KNOB dev.ports: API port the UI proxies /api to; UI port is Vite's default 5173
        // RESUMATE_API_PORT points the sandbox UI at the sandbox API (scripts/sandbox.py).
        target: `http://127.0.0.1:${process.env.RESUMATE_API_PORT || '8000'}`,
        changeOrigin: true,
      },
    },
  },
})
