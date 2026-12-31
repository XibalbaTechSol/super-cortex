import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Prototype is served standalone (vite dev/preview) and never replaces viewer/.
// base './' keeps the eventual static build mountable under any Starlette path.
export default defineConfig({
  plugins: [react()],
  base: './',
});
