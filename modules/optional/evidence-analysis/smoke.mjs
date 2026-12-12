import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// Development check from the project root. Install a copy outside the source tree.
const { ModuleInstaller } = await import(pathToFileURL(path.resolve('bin/module-installer.js')).href);
const { loadExtensions } = await import(pathToFileURL(path.resolve('node_modules/@earendil-works/pi-coding-agent/dist/core/extensions/loader.js')).href);
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'evidence-'));
try {
  const cwd = path.join(temp, '工作区 A');
  fs.mkdirSync(cwd);
  const installer = new ModuleInstaller(path.join(temp, 'modules'));
  const installed = installer.install(fileURLToPath(new URL('.', import.meta.url)));
  const manifest = JSON.parse(fs.readFileSync(path.join(installed.path, 'manifest.json'), 'utf8'));
  const loaded = await loadExtensions(manifest.entrypoints.piExtensions.map(entry => path.join(installed.path, entry)), cwd);
  assert.deepEqual(loaded.errors, []);
  const { tools, handlers } = loaded.extensions[0];
  assert.equal(handlers.size, 0);
  const call = async (name, params) => (await tools.get(name).definition.execute('test', params, undefined, undefined, { cwd })).details;
  const file = '客流.csv';
  const source = path.join(cwd, file);
  const csv = '区域,时段,人数\n东区,早,0\n东区,早,12\n东区,早,\n西区,早,20\n东区,晚,99\n';
  fs.writeFileSync(source, csv);
  assert.equal((await call('inspect_table', { file })).missing['人数'], 1);
  assert.deepEqual(fs.readdirSync(cwd), [file]);
  const query = { file, groupBy: '区域', filters: [{ column: '时段', value: '早' }], operation: 'avg', column: '人数' };
  const result = await call('analyze_table', query);
  assert.deepEqual(result.preview, [
    { group: '东区', rows: 3, valid: 2, value: '6' },
    { group: '西区', rows: 1, valid: 1, value: '20' },
  ]);
  const verify = () => call('verify_evidence', { evidenceId: result.evidenceId });
  assert.equal((await verify()).verified, true);
  assert.equal((await call('analyze_table', query)).evidenceId, result.evidenceId);
  await assert.rejects(call('inspect_table', { file: '../outside.csv' }), /相对路径/);
  fs.writeFileSync(source, csv.replace('12', '13'));
  await assert.rejects(verify(), /来源文件/);
  fs.writeFileSync(source, csv);
  for (const name of ['result.csv', 'report.md', 'evidence.json']) {
    const target = path.join(cwd, result.directory, name);
    const original = fs.readFileSync(target);
    fs.writeFileSync(target, original.toString().replace(/东区|早/, '修改'));
    await assert.rejects(verify(), /不符/);
    fs.writeFileSync(target, original);
  }
  installer.uninstall(installed.id);
  assert.equal(installer.catalog().length, 0);
  console.log('Evidence Analysis smoke passed');
} finally {
  fs.rmSync(temp, { recursive: true, force: true });
}
