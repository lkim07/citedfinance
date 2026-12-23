import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// 개발 중에도 화면과 API를 '같은 주소'로 (Phase 11-3).
// 화면(5173)이 API(8000)를 직접 부르면 다른 사이트라서 로그인 쿠키(SameSite=Lax)가 따라가지 않는다.
// 그래서 개발 서버가 API 경로를 8000으로 대신 전달한다. 배포에서는 FastAPI가 화면과 API를 같이 준다.
// changeOrigin: false = Host 머리말을 바꾸지 않는다: 서버의 Origin 검사가 '같은 사이트'로 본다
const API_PATHS = ['/auth', '/me', '/ask', '/compare', '/answers', '/companies', '/documents',
                   '/docs', '/openapi.json', '/reports', '/feedback', '/health']
const target = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(API_PATHS.map((p) => [p, { target, changeOrigin: false }])),
  },
})