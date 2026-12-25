import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { test } from 'node:test';
import { signFile } from './sign-file.mjs';

function fixture(t, filename = 'OpenJarvis setup.exe') {
  const folder = mkdtempSync(join(tmpdir(), 'signpath-hook-test-'));
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  const source = join(folder, filename);
  const uninstaller = filename.endsWith('.tmp');
  const original = uninstaller ? 'MZ original uninstaller bytes' : 'original unsigned bytes';
  const signedName = uninstaller ? 'OpenJarvis-uninstaller.exe' : basename(source);
  mkdirSync(dirname(source), { recursive: true });
  writeFileSync(source, original);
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
      if (uninstaller) {
        assert.equal(basename(paths[0]), signedName);
        assert.equal(readFileSync(paths[0], 'utf8'), original);
        assert.notEqual(paths[0], source);
      } else {
        assert.deepEqual(paths, [source]);
      }
      assert.equal(root, dirname(paths[0]));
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
      writeFileSync(join(options.env['INPUT_OUTPUT-ARTIFACT-DIRECTORY'], signedName), 'signed bytes');
    } else {
      assert.equal(command, 'pwsh');
      assert.equal(args.at(-1), env.SIGNPATH_CERTIFICATE_THUMBPRINT);
      assert.equal(readFileSync(source, 'utf8'), original);
      verifications++;
    }
    return { status: 0 };
  };
  return { folder, source, original, env, artifactClient, run, counts: () => ({ uploads, verifications }) };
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

test('retains upstream NSIS and WiX plugins without submitting or modifying them', async (t) => {
  const f = fixture(t);
  for (const staged of [
    'release/nsis/x64/Plugins/x86-unicode/NSISdl.dll',
    'x86_64-pc-windows-msvc/release/nsis/x64/Plugins/x86-unicode/nsis_tauri_utils.dll',
    'aarch64-pc-windows-msvc/release/nsis/arm64/Plugins/x86-unicode/System.dll',
    'release/wix/x64/wix/WixUtilExtension.dll',
    'x86_64-pc-windows-msvc/release/wix/x64/wix/WixUIExtension.dll',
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
    'frontend/src-tauri/target/release/nsis/x64/Plugins/x86-unicode/WixUIExtension.dll',
    'frontend/src-tauri/target/release/wix/x64/wix/System.dll',
    'frontend/src-tauri/target/release/wix/x64/wix/UnrecognizedExtension.dll',
    'frontend/src-tauri/target/release/WixUtilExtension.dll',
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

test('signs the NSIS temporary PE as an EXE before replacing the temporary file', async (t) => {
  const f = fixture(t, 'nst54EC.tmp');
  await signFile(f.source, f);
  assert.equal(readFileSync(f.source, 'utf8'), 'signed bytes');
  assert.deepEqual(f.counts(), { uploads: 1, verifications: 1 });
});

test('rejects temporary files that are not NSIS PE executables', async (t) => {
  const f = fixture(t, 'nst54EC.tmp');
  writeFileSync(f.source, 'not a PE');
  await assert.rejects(signFile(f.source, f), /Expected a PE executable/);
  assert.deepEqual(f.counts(), { uploads: 0, verifications: 0 });
});

test('requires a verified uninstaller and clears that proof after a failed retry', async (t) => {
  const uninstaller = fixture(t, 'nst54EC.tmp');
  const installer = fixture(t,
    'frontend/src-tauri/target/release/bundle/nsis/OpenJarvis_1.2.3_x64-setup.exe');
  installer.env.RUNNER_TEMP = uninstaller.folder;
  await assert.rejects(signFile(installer.source, installer), /uninstaller has not been verified/);
  assert.equal(installer.counts().uploads, 0);
  await signFile(uninstaller.source, uninstaller);
  await signFile(installer.source, installer);
  assert.equal(installer.counts().uploads, 1);

  writeFileSync(uninstaller.source, uninstaller.original);
  await assert.rejects(signFile(uninstaller.source, {
    ...uninstaller, run: () => ({ status: 1 }),
  }), /SignPath signing failed/);
  await assert.rejects(signFile(installer.source, installer), /uninstaller has not been verified/);
  assert.equal(installer.counts().uploads, 1);
});
