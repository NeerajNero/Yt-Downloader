import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { VitePWA } from 'vite-plugin-pwa'

export default defineConfig({
  plugins: [
    react(),
    VitePWA({
      // No offline copy: the app only works with the server on this PC, and a saved copy kept showing the page from
      // before an update. This sw.js removes the one older versions installed, then reloads the page.
      selfDestroying: true,
      injectRegister: null,
      manifest: {
        name: 'YT Studio',
        short_name: 'YT Studio',
        description: 'Shorts pipeline control',
        theme_color: '#101317',
        background_color: '#101317',
        display: 'standalone',
        icons: [
          { src: '/icon-192.png', sizes: '192x192', type: 'image/png' },
          { src: '/icon-512.png', sizes: '512x512', type: 'image/png' },
          { src: '/icon-512.png', sizes: '512x512', type: 'image/png', purpose: 'maskable' },
        ],
      },
    }),
  ],
  server: {
    port: 5173,
    proxy: { '/api': { target: 'http://localhost:8765' } },
  },
})
