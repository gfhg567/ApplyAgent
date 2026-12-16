import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Renderer is loaded from the privileged `app://applyagent` protocol in Electron.
export default defineConfig({
  base: './',
  plugins: [react()],
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'chrome130',
  },
});
