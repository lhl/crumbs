import assert from 'node:assert/strict';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { build, createServer } from 'vite';

test('legacy files stay outside the published assets and the dev server', async (t) => {
  const root = mkdtempSync('./.test-');
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const file = (...parts) => join(root, ...parts);
  copyFileSync('vite.config.js', file('vite.config.js'));
  mkdirSync(file('public', 'photos'), { recursive: true });
  mkdirSync(file('basemap', 'tiles'), { recursive: true });
  writeFileSync(file('index.html'), '<h1>web</h1>');
  writeFileSync(file('public', 'crumbs-data.json'), '{"privateFixture":true}');
  writeFileSync(file('public', 'photos', 'preview.jpg'), 'privateFixture');
  writeFileSync(file('basemap', 'tiles', 'protomaps-demo.pmtiles'), 'sample tiles');
  const config = { root, logLevel: 'silent' };
  await build(config);
  assert.ok(existsSync(file('dist', 'tiles', 'protomaps-demo.pmtiles')));
  for (const path of ['crumbs-data.json', 'photos', 'public']) assert.ok(!existsSync(file('dist', path)));
  const server = await createServer({ ...config, server: { host: '127.0.0.1', port: 0 } });
  t.after(() => server.close());
  await server.listen();
  const base = server.resolvedUrls.local[0];
  assert.equal(await (await fetch(base + 'tiles/protomaps-demo.pmtiles')).text(), 'sample tiles');
  for (const path of ['crumbs-data.json', 'photos/preview.jpg', 'public/crumbs-data.json',
    'public/crumbs-data.json?raw', 'public/photos/preview.jpg']) {
    const res = await fetch(base + path, { headers: { Accept: 'application/json' } });
    assert.ok(!res.ok, path);
    assert.doesNotMatch(await res.text(), /privateFixture/);
  }
  writeFileSync(file('basemap', 'crumbs-data.json'), '{}');
  await assert.rejects(build(config), /Unexpected file/);
});
