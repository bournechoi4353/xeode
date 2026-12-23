import { defineConfig } from 'vite';

// Fixed names and one file each, because the server gives out nothing but these.
export default defineConfig({
  base: './',
  build: {
    outDir: '../xeode3d/site',
    emptyOutDir: true,
    target: 'es2022',
    chunkSizeWarningLimit: 1000,
    rolldownOptions: { output: { entryFileNames: 'app.js', assetFileNames: 'app[extname]' } },
  },
});
