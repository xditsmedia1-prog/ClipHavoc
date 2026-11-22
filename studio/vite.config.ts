import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'path';

export default defineConfig({
  plugins: [react()],
  publicDir: path.resolve(__dirname, '../remotion/public'),
  resolve: {
    alias: {
      '@remotion-src': path.resolve(__dirname, '../remotion/src'),
      '@': path.resolve(__dirname, './src'),
      'remotion': path.resolve(__dirname, './node_modules/remotion'),
      '@remotion/player': path.resolve(__dirname, './node_modules/@remotion/player'),
      '@remotion/media': path.resolve(__dirname, './node_modules/@remotion/media'),
      'react': path.resolve(__dirname, './node_modules/react'),
      'react-dom': path.resolve(__dirname, './node_modules/react-dom'),
    },
    dedupe: ['remotion', '@remotion/player', '@remotion/media', 'react', 'react-dom'],
  },
  server: {
    port: 5173,
    host: '127.0.0.1',
    fs: {
      allow: [
        path.resolve(__dirname),
        path.resolve(__dirname, '../remotion'),
      ],
    },
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8787',
        changeOrigin: true,
      },
    },
  },
});
