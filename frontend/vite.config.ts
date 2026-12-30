import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The UI and API share 'one origin' during development too (Phase 11-3).
// If the UI (5173) called the API (8000) directly, it would be another site and the sign-in cookie (SameSite=Lax) would not go along.
// So the dev server forwards API paths to 8000. In deployment FastAPI serves both the UI and the API.
// changeOrigin: false = keep the Host header, so the server's Origin check sees 'same site'
const API_PATHS = ['/auth', '/me', '/ask', '/compare', '/answers', '/companies', '/documents',
                   '/docs', '/openapi.json', '/reports', '/feedback', '/health']
const target = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(API_PATHS.map((p) => [p, { target, changeOrigin: false }])),
  },
})