import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { test } from 'node:test';
import { signFile } from './sign-file.mjs';

function fixture(t) {
  const folder = mkdtempSync(join(tmpdir(), 'signpath-hook-test-'));
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  const source = join(folder, 'OpenJarvis setup.exe');
  writeFileSync(source, 'original unsigned bytes');
  writeFileSync(join(folder, 'index.js'), '// signer fixture');
  const env = {
    SIGNPATH_API_TOKEN: 'test-token',
    SIGNPATH_ORGANIZATION_ID: 'test-org',
    SIGNPATH_PROJECT_SLUG: 'test-project',
    SIGNPATH_SIGNING_POLICY_SLUG: 'test-policy',
    SIGNPATH_CERTIFICATE_THUMBPRINT: 'test-thumbprint',
    SIGNPATH_PRODUCT_VERSION: '1.2.3',
    SIGNPATH_ACTION_DIRECTORY: folder,
    GITHUB_TOKEN: 'test-github-token',
    GITHUB_WORKSPACE: folder,
    RUNNER_TEMP: folder,
  };
  let uploads = 0;
  const artifactClient = {
    async uploadArtifact(name, paths, root, options) {
      assert.match(name, /^windows-signing-/);
      assert.deepEqual(paths, [source]);
      assert.equal(root, folder);
      assert.equal(options.compressionLevel, 0);
      uploads++;
      return { id: 42 };
    },
  };
  let verifications = 0;
  const run = (command, args, options) => {
    if (command === process.execPath) {
      assert.equal(options.env['INPUT_GITHUB-ARTIFACT-ID'], '42');
      assert.equal(options.env['INPUT_PROJECT-SLUG'], env.SIGNPATH_PROJECT_SLUG);
      assert.equal(options.env.INPUT_PARAMETERS, 'version: "1.2.3"');
      writeFileSync(join(options.env['INPUT_OUTPUT-ARTIFACT-DIRECTORY'], basename(source)), 'signed bytes');
    } else {
      assert.equal(command, 'pwsh');
      assert.equal(args.at(-1), env.SIGNPATH_CERTIFICATE_THUMBPRINT);
      assert.equal(readFileSync(source, 'utf8'), 'original unsigned bytes');
      verifications++;
    }
    return { status: 0 };
  };
  return { folder, source, env, artifactClient, run, counts: () => ({ uploads, verifications }) };
}

test('uploads the original and replaces it only after signature verification', async (t) => {
  const f = fixture(t);
  await signFile(f.source, f);
  assert.equal(readFileSync(f.source, 'utf8'), 'signed bytes');
  assert.deepEqual(f.counts(), { uploads: 1, verifications: 1 });
  assert.deepEqual(readdirSync(f.folder).sort(), ['OpenJarvis setup.exe', 'index.js']);
});

test('a rejected signing request leaves the original intact', async (t) => {
  const f = fixture(t);
  await assert.rejects(signFile(f.source, { ...f, run: () => ({ status: 1 }) }), /signing failed/);
  assert.equal(readFileSync(f.source, 'utf8'), 'original unsigned bytes');
});

test('an untrusted or wrong-certificate result leaves the original intact', async (t) => {
  const f = fixture(t);
  const run = (command, args, options) => command === 'pwsh'
    ? { status: 1 } : f.run(command, args, options);
  await assert.rejects(signFile(f.source, { ...f, run }), /verification failed/);
  assert.equal(readFileSync(f.source, 'utf8'), 'original unsigned bytes');
});

test('missing signed output fails without replacing the original', async (t) => {
  const f = fixture(t);
  await assert.rejects(signFile(f.source, { ...f, run: () => ({ status: 0 }) }), /expected signed file/);
  assert.equal(readFileSync(f.source, 'utf8'), 'original unsigned bytes');
});

test('configuration is checked before uploading any file', async (t) => {
  const f = fixture(t);
  delete f.env.SIGNPATH_API_TOKEN;
  await assert.rejects(signFile(f.source, f), /Missing SIGNPATH_API_TOKEN/);
  assert.equal(f.counts().uploads, 0);
});

test('a failed GitHub artifact upload prevents a signing request', async (t) => {
  const f = fixture(t);
  const artifactClient = { async uploadArtifact() { return {}; } };
  await assert.rejects(signFile(f.source, { ...f, artifactClient }), /artifact ID/);
  assert.equal(f.counts().verifications, 0);
});

test('retains upstream NSIS plugins without submitting or modifying them', async (t) => {
  const f = fixture(t);
  for (const staged of [
    'release/nsis/x64/Plugins/x86-unicode/NSISdl.dll',
    'x86_64-pc-windows-msvc/release/nsis/x64/Plugins/x86-unicode/nsis_tauri_utils.dll',
    'aarch64-pc-windows-msvc/release/nsis/arm64/Plugins/x86-unicode/System.dll',
  ]) {
    const plugin = join(f.folder, 'frontend/src-tauri/target', staged);
    mkdirSync(dirname(plugin), { recursive: true });
    writeFileSync(plugin, 'upstream plugin bytes');
    await signFile(plugin, f);
    assert.equal(readFileSync(plugin, 'utf8'), 'upstream plugin bytes');
  }
  assert.deepEqual(f.counts(), { uploads: 0, verifications: 0 });
});

test('rejects other DLLs and plugin names outside the upstream staging directory', async (t) => {
  const f = fixture(t);
  for (const staged of [
    'System.dll',
    'frontend/src-tauri/target/release/openjarvis.dll',
    'frontend/src-tauri/target/release/nsis/x64/Plugins/x86-unicode/openjarvis.dll',
    'other-project/target/release/nsis/x64/Plugins/x86-unicode/NSISdl.dll',
  ]) {
    const dll = join(f.folder, staged);
    mkdirSync(dirname(dll), { recursive: true });
    writeFileSync(dll, 'unchanged DLL bytes');
    await assert.rejects(signFile(dll, f), /Expected a Windows executable or MSI/);
    assert.equal(readFileSync(dll, 'utf8'), 'unchanged DLL bytes');
  }
  assert.deepEqual(f.counts(), { uploads: 0, verifications: 0 });
});
