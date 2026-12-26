import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', strictPort: true },
  preview: { host: '127.0.0.1' },
  build: { target: 'es2022', license: { fileName: 'THIRD_PARTY_NOTICES.md' } },
})
