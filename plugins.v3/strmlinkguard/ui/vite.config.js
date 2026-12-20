import { federation } from '@module-federation/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [
    vue(),
    federation({
      name: 'StrmLinkGuard',
      filename: 'assets/remoteEntry.js',
      exposes: {
        './Config': './src/components/Config.vue',
        './Page': './src/components/Page.vue',
      },
      dts: false,
      shared: {
        vue: { requiredVersion: false, import: false },
      },
    }),
  ],
  build: {
    target: 'esnext',
    outDir: '../dist',
    emptyOutDir: true,
    cssCodeSplit: true,
  },
})
