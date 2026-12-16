import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

const PAGE_CHUNK_NAMES: Record<string, string> = {
  LandingPage: 'page-landing',
  LoginPage: 'page-login',
  DashboardPage: 'page-dashboard',
  RevealPage: 'page-reveal',
  UsagePage: 'page-usage',
  NodesPage: 'page-nodes',
  ClientsPage: 'page-clients',
  DocsPage: 'page-docs',
  AdminPage: 'page-admin',
  AuditPage: 'page-audit',
  IpPoolPage: 'page-ippool',
  IpPoolPublicPage: 'page-ippool-public',
};

export default defineConfig({
  base: '/static/ui/',
  plugins: [react(), tailwindcss()],
  build: {
    outDir: '../src/ui/static',
    emptyOutDir: true,
    cssCodeSplit: false,
    manifest: 'manifest.json',
    rollupOptions: {
      input: 'src/main.tsx',
      output: {
        entryFileNames: 'app.js',
        hashCharacters: 'hex',
        chunkFileNames: (info) =>
          `chunk-${info.name.replace(/[^a-zA-Z0-9-]/g, '-').toLowerCase()}-[hash:8].js`,
        assetFileNames: (info) =>
          info.name?.endsWith('.css') ? 'app.css' : 'asset-[name][extname]',
        manualChunks(rawId) {
          const id = rawId.replace(/\\/g, '/');
          if (
            id.includes('/node_modules/react/') ||
            id.includes('/node_modules/react-dom/') ||
            id.includes('/node_modules/scheduler/')
          ) {
            return 'vendor-react';
          }
          if (
            id.includes('/src/components/SiteAmbientBackdrop.') ||
            id.includes('/src/components/awesome-ui/AmberEmbersBackdrop.') ||
            id.includes('/src/components/awesome-ui/PointerRipples.')
          ) {
            return 'ambient-backdrop';
          }
          if (id.includes('/src/components/globe/')) {
            return 'clash-globe';
          }
          if (id.includes('/src/components/showcase/')) {
            return 'pool-showcase';
          }
          if (
            id.includes('/src/components/ippool/') ||
            id.includes('/src/layout/PoolConsoleShell.') ||
            id.includes('/src/pages/IpPoolPage.')
          ) {
            return 'page-ippool';
          }
          if (
            id.includes('vite/preload-helper') ||
            id.includes('/src/lib/') ||
            id.includes('/src/layout/') ||
            id.includes('/src/components/AppErrorBoundary.') ||
            id.includes('/src/components/awesome-ui/') ||
            id.includes('/src/components/BrandMark.')
          ) {
            return 'app-shared';
          }
          const pageMatch = id.match(/\/src\/pages\/([A-Za-z0-9]+)\.tsx$/);
          if (pageMatch && PAGE_CHUNK_NAMES[pageMatch[1]]) {
            return PAGE_CHUNK_NAMES[pageMatch[1]];
          }
          return undefined;
        },
      },
    },
  },
});
