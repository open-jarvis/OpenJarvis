import { randomUUID } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { basename, dirname, extname, join, relative, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { DefaultArtifactClient } from '@actions/artifact';

const scriptDirectory = dirname(fileURLToPath(import.meta.url));
const upstreamNsisPlugins = new Set([
  'nsisdl.dll', 'startmenu.dll', 'system.dll', 'nsdialogs.dll', 'nsis_tauri_utils.dll',
]);

function stagedPath(source, env) {
  if (!env.GITHUB_WORKSPACE) return '';
  return relative(resolve(env.GITHUB_WORKSPACE, 'frontend/src-tauri/target'), source)
    .replaceAll('\\', '/');
}

function isUpstreamInstallerPlugin(source, env) {
  const staged = stagedPath(source, env);
  if (/^(?:x86_64-pc-windows-msvc\/)?release\/wix\/x64\/wix\/Wix(?:UI|Util)Extension\.dll$/i.test(staged)) {
    return true;
  }
  return upstreamNsisPlugins.has(basename(source).toLowerCase()) &&
    /^(?:(?:x86_64|aarch64)-pc-windows-msvc\/)?release\/nsis\/(?:x64|arm64)\/Plugins\/x86-unicode\/[^/]+$/i.test(staged);
}

// Tauri calls this hook for the app, the NSIS uninstaller, and the installers.
// Each request uses a GitHub-hosted artifact so SignPath can verify its origin.
export async function signFile(path, {
  env = process.env,
  artifactClient = new DefaultArtifactClient(),
  run = spawnSync,
} = {}) {
  const source = resolve(path);
  const uninstaller = /^nst[0-9a-f]+\.tmp$/i.test(basename(source));
  const receiptPath = env.RUNNER_TEMP && join(env.RUNNER_TEMP, 'signpath-nsis-uninstaller.json');
  if (receiptPath && (uninstaller || basename(source).toLowerCase() === 'openjarvis-desktop.exe')) {
    rmSync(receiptPath, { force: true });
  }
  if (!statSync(source).isFile()) {
    throw new Error(`Expected a Windows executable or MSI: ${source}`);
  }
  // Tauri also invokes this hook for copied upstream NSIS and WiX plugins.
  // Foundation certificates may sign our own binaries, so retain those DLLs
  // byte-for-byte. Other DLLs and unexpected staging paths remain errors.
  if (isUpstreamInstallerPlugin(source, env)) return;
  if (uninstaller && readFileSync(source).subarray(0, 2).toString() !== 'MZ') {
    throw new Error('Expected a PE executable for the temporary NSIS uninstaller');
  }
  if (!uninstaller && !['.exe', '.msi'].includes(extname(source).toLowerCase())) {
    throw new Error(`Expected a Windows executable or MSI: ${source}`);
  }
  for (const name of [
    'SIGNPATH_API_TOKEN', 'SIGNPATH_ORGANIZATION_ID', 'SIGNPATH_PROJECT_SLUG',
    'SIGNPATH_SIGNING_POLICY_SLUG', 'SIGNPATH_CERTIFICATE_THUMBPRINT',
    'SIGNPATH_PRODUCT_VERSION',
    'SIGNPATH_ACTION_DIRECTORY', 'RUNNER_TEMP', 'GITHUB_TOKEN', 'GITHUB_WORKSPACE',
  ]) {
    if (!env[name]) throw new Error(`Missing ${name}`);
  }
  const action = join(env.SIGNPATH_ACTION_DIRECTORY, 'index.js');
  if (!existsSync(action)) throw new Error('The pinned SignPath action is missing');
  const receipt = {
    version: env.SIGNPATH_PRODUCT_VERSION,
    thumbprint: env.SIGNPATH_CERTIFICATE_THUMBPRINT,
    run: env.GITHUB_RUN_ID || '',
    attempt: env.GITHUB_RUN_ATTEMPT || '',
  };
  // NSIS does not enforce the finalizer's exit code by default. A failed
  // uninstaller hook must prevent the outer setup EXE from being signed.
  if (/^(?:(?:x86_64|aarch64)-pc-windows-msvc\/)?release\/bundle\/nsis\/[^/]+\.exe$/i.test(stagedPath(source, env))) {
    if (!existsSync(receiptPath) ||
        JSON.stringify(JSON.parse(readFileSync(receiptPath, 'utf8'))) !== JSON.stringify(receipt)) {
      throw new Error('The NSIS uninstaller has not been verified for this build');
    }
  }
  const output = mkdtempSync(join(env.RUNNER_TEMP, 'signpath-'));
  try {
    // !uninstfinalize supplies nstXXXX.tmp. Give the PE an .exe name in the
    // upload ZIP so the provider and Windows select Authenticode verification.
    let input = source;
    if (uninstaller) {
      const unsigned = join(output, 'unsigned');
      mkdirSync(unsigned);
      input = join(unsigned, 'OpenJarvis-uninstaller.exe');
      copyFileSync(source, input);
    }
    const { id } = await artifactClient.uploadArtifact(
      `windows-signing-${randomUUID()}`, [input], dirname(input),
      { retentionDays: 7, compressionLevel: 0 },
    );
    if (!id) throw new Error('GitHub did not return an uploaded artifact ID');
    const result = run(process.execPath, [action], {
      // Tauri captures signing-command stdout. Send provider diagnostics to
      // stderr too so a rejected request remains visible in the build error.
      stdio: ['inherit', 2, 2],
      env: {
        ...env,
        'INPUT_CONNECTOR-URL': 'https://pipelineconnector.connectors.signpath.io/GitHubActions/GitHubCom',
        'INPUT_API-TOKEN': env.SIGNPATH_API_TOKEN,
        'INPUT_ORGANIZATION-ID': env.SIGNPATH_ORGANIZATION_ID,
        'INPUT_PROJECT-SLUG': env.SIGNPATH_PROJECT_SLUG,
        'INPUT_SIGNING-POLICY-SLUG': env.SIGNPATH_SIGNING_POLICY_SLUG,
        'INPUT_ARTIFACT-CONFIGURATION-SLUG': env.SIGNPATH_ARTIFACT_CONFIGURATION_SLUG || '',
        INPUT_PARAMETERS: `version: ${JSON.stringify(env.SIGNPATH_PRODUCT_VERSION)}`,
        'INPUT_GITHUB-ARTIFACT-ID': String(id),
        'INPUT_GITHUB-TOKEN': env.GITHUB_TOKEN,
        'INPUT_WAIT-FOR-COMPLETION': 'true',
        'INPUT_WAIT-FOR-COMPLETION-TIMEOUT-IN-SECONDS': '1800',
        'INPUT_SERVICE-UNAVAILABLE-TIMEOUT-IN-SECONDS': '600',
        'INPUT_DOWNLOAD-SIGNED-ARTIFACT-TIMEOUT-IN-SECONDS': '300',
        'INPUT_OUTPUT-ARTIFACT-DIRECTORY': output,
        'INPUT_SKIP-DECOMPRESS': 'false',
      },
    });
    if (result.error || result.status !== 0) throw new Error('SignPath signing failed');
    const signed = join(output, basename(input));
    if (!existsSync(signed) || statSync(signed).size === 0) {
      throw new Error('SignPath did not return the expected signed file');
    }
    const verify = run('pwsh', [
      '-NoLogo', '-NoProfile', '-NonInteractive', '-File',
      join(scriptDirectory, 'verify-signature.ps1'), '-Path', signed,
      '-ExpectedThumbprint', env.SIGNPATH_CERTIFICATE_THUMBPRINT,
    ], { stdio: 'inherit', env });
    if (verify.error || verify.status !== 0) throw new Error('Authenticode verification failed');
    copyFileSync(signed, source);
    if (uninstaller) writeFileSync(receiptPath, JSON.stringify(receipt));
  } finally {
    rmSync(output, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  signFile(process.argv[2]).catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
