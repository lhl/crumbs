import { existsSync, lstatSync, readdirSync, realpathSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';

// Vite serves and copies every file under publicDir, outside server.fs.deny.
// Reserve it exclusively for the assets produced by tools/fetch-tiles.sh.
const basemap = fileURLToPath(new URL('./basemap', import.meta.url));
const assets = [
  /^tiles\/protomaps-(demo|globe)\.pmtiles$/,
  /^fonts\/(OFL\.txt|Noto Sans[ A-Za-z0-9]*\/\d+-\d+\.pbf)$/,
  /^sprites\/v4\/(black|dark|grayscale|light|white)(@2x)?\.(json|png)$/,
];
function checkBasemap(directory) {
  if (lstatSync(directory).isSymbolicLink()) throw new Error('Linked basemap directory');
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) {
      checkBasemap(path);
      continue;
    }
    // Some glyph stacks share files through links within the font directory.
    for (const file of [path, realpathSync(path)]) {
      const name = relative(basemap, file).split(sep).join('/');
      if (!assets.some((pattern) => pattern.test(name)) || !lstatSync(realpathSync(file)).isFile()) {
        throw new Error('Unexpected file in basemap/. Only downloaded map assets belong there.');
      }
    }
  }
}
if (existsSync(basemap)) checkBasemap(basemap);

export default defineConfig({
  publicDir: 'basemap',
  server: { fs: { allow: ['index.html', 'src', 'node_modules'] } },
  build: {
    rollupOptions: { output: { manualChunks: { maplibre: ['maplibre-gl'] } } },
  },
});
