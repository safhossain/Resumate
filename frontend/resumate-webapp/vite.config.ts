import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [tailwindcss(), vue()],
  server: {
    proxy: {
      '/api': {
        // KNOB dev.ports: API port the UI proxies /api to; UI port is Vite's default 5173
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
