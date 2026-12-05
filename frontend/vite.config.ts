import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig, type Connect } from 'vite'
import react from '@vitejs/plugin-react'

const workspacePage: Connect.NextHandleFunction = (request, _response, next) => {
  const [path, query] = (request.url ?? '').split('?')
  if (/^\/(portfolio|watchlist|strategy|transactions|portfolio-assistant)\/?$/i.test(path)) {
    request.url = query ? `/workspace.html?${query}` : '/workspace.html'
  }
  next()
}

export default defineConfig({
  plugins: [
    react(),
    {
      name: 'site-entry-pages',
      transformIndexHtml(html) {
        if (!html.includes('<!-- cover-styles -->')) return html
        const css = readFileSync(new URL('./src/styles/cover.css', import.meta.url), 'utf8')
        return html.replace('<!-- cover-styles -->', () => `<style>${css}</style>`)
      },
      configureServer(server) {
        server.middlewares.use(workspacePage)
      },
      configurePreviewServer(server) {
        server.middlewares.use(workspacePage)
      },
    },
  ],
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8000',
      '/health': 'http://127.0.0.1:8000',
    },
  },
  build: {
    rollupOptions: {
      input: {
        cover: fileURLToPath(new URL('./index.html', import.meta.url)),
        workspace: fileURLToPath(new URL('./workspace.html', import.meta.url)),
      },
      output: {
        manualChunks: {
          react: ['react', 'react-dom', 'react-router-dom'],
          antd: ['antd', '@ant-design/icons', 'dayjs'],
          echarts: ['echarts', 'echarts-for-react'],
        },
      },
    },
  },
})
