import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    globals: true,
    environmentOptions: {
      jsdom: {
        // jsdom disables origin-scoped storage for its default opaque origin.
        // A stable local origin keeps ThemeToggle and the test cleanup hook
        // compatible across supported Node versions.
        url: 'http://localhost:4173/',
      },
    },
  },
});
