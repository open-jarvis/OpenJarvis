# Windows release signing

The desktop workflow configures Tauri's `bundle.windows.signCommand` to run
`sign-file.mjs` for the application, NSIS uninstaller, and installers. The hook
uploads each unsigned file as a GitHub Actions artifact and submits its ID to
the pinned official SignPath action. SignPath retrieves the artifact from GitHub
and verifies its build origin. A signed file replaces the original only after
Windows verifies its certificate, timestamp, and expected certificate thumbprint.
Tauri then generates updater signatures over the final Authenticode-signed bytes.
The artifact configuration also requires the `OpenJarvis` product name and the
build's Tauri product version for PE files, and a versioned OpenJarvis MSI name.
NSIS supplies its generated uninstaller as `nstXXXX.tmp`; the hook uploads an
EXE-named copy and replaces the temporary file only after signature verification.
The final setup EXE requires a verification record for that uninstaller from the
same build, so an ignored NSIS finalizer failure cannot publish a partially
signed installer.

## Account setup

The existing SignPath organization is `OpenJarvis [OSS]`, ID
`f0a8257c-d9c7-47ef-a9d4-bcc1c9f46741`.

1. Sign in to a personal SignPath account using the address that received the
   invitation, then accept the organization invitation if still pending.
2. Use the existing `CI builds` technical account for workflow submissions. It
   does not need an interactive sign-in or manual email confirmation. Dashboard
   access belongs to the personal account, not this CI account.
3. Create a project for `https://github.com/open-jarvis/OpenJarvis` and use the
   XML from `artifact-configuration.xml`. Each uploaded ZIP contains one file.
4. Link the GitHub.com trusted build system to the project and retain the
   Foundation program's build-origin verification requirements. Install the
   SignPath GitHub App for `open-jarvis/OpenJarvis`. The live connector rejects
   requests without it: `Failed to retrieve GitHub App token`. The app requests
   repository and organization administration write access, so an organization
   owner must approve its installation. Select only the OpenJarvis repository.
5. Grant the CI user submitter access to the project's signing policy and store
   its API token in the repository secret listed below. Keep the token out of
   source files and logs.
6. Complete a test-certificate signing request and send SignPath the request and
   workflow links for its technical review. The September 25 onboarding email
   states that the Foundation orders/imports the production certificate after
   this review. A test certificate does not satisfy the production verification.
7. Set the production signing policy and certificate thumbprint, then run the
   desktop release workflow and inspect the SignPath requests and Windows
   signature verification results before publishing a stable release.

The existing project slug is `OpenJarvis`. The GitHub App is installed, the
GitHub.com trusted build system is linked, and the CI account has submitter
access to `test-signing` and `release-signing`. The ZIP configuration in this
directory is installed as `windows-desktop`. While the release certificate
shows `CSR pending`, leave the production thumbprint unset.

Stable desktop tags require signed Windows builds and fail before release cleanup
if the production credentials are missing. With no production thumbprint, the
rolling `desktop-edge` build publishes and verifies macOS and Linux only. It
stops before cleanup if that would remove existing Windows downloads. Setting
the production thumbprint restores both Windows targets on the next edge build.

Both signing policies require the linked GitHub trusted build system, verify the
repository origin, and restrict build definitions to `.github/workflows/desktop.yml`.
The production policy retains its required manual approval by Elliot Slusky.
Approve each request in SignPath while the release build waits for completion.

For onboarding, dispatch **Desktop Build & Release** with `signing_test: true`.
It first builds and signs the small first-party `probe.cs` executable to check
credentials, GitHub App access, origin verification, and the artifact rules.
It then builds x64 EXE/MSI and ARM64 EXE installers with the fixed
`test-signing` policy and uploads test-only workflow artifacts after verification.
Only the temporary test runners trust the pinned public `test-certificate.cer`.
Production jobs retain their normal Windows certificate trust requirements.

Both workflows verify each installer before installing the NSIS package and
extracting the MSI on the runner. They check the app from each package and the
NSIS uninstaller against the expected certificate and require timestamps.
Tauri restores the unsigned build output after packaging, so checking that
loose executable would give a misleading result.

## GitHub configuration

| Name | Location | Value |
| --- | --- | --- |
| `SIGNPATH_API_TOKEN` | Actions secret | Existing CI user's API token |
| `SIGNPATH_ORGANIZATION_ID` | Actions variable | `f0a8257c-d9c7-47ef-a9d4-bcc1c9f46741` |
| `SIGNPATH_PROJECT_SLUG` | Actions variable | Project slug from the account |
| `SIGNPATH_SIGNING_POLICY_SLUG` | Actions variable | Production signing policy slug |
| `SIGNPATH_ARTIFACT_CONFIGURATION_SLUG` | Actions variable | `windows-desktop` |
| `SIGNPATH_CERTIFICATE_THUMBPRINT` | Actions variable | Production certificate's SHA-1 thumbprint |

The job needs `actions: read` and `contents: write`, in addition to the artifact
runtime credentials supplied automatically to GitHub JavaScript actions.
Signing credentials are available to the release build, which runs on tag pushes
and manual dispatch. Pull request test installers use their existing unsigned
build path.

## Local verification

```sh
cd .github/signpath
npm ci --ignore-scripts
npm audit
npm test
```

The hook tests cover successful replacement, signing failure, wrong/untrusted
certificate rejection, missing signed output, configuration errors, and artifact
upload failure. The real SignPath submission requires the CI token and an
approved GitHub App installation; use the `signing_test` dispatch for end-to-end
validation.

## Scope

The signing hook covers first-party desktop binaries and the EXE/MSI installers.
It preserves Ollama's upstream signatures and leaves five NSIS/Tauri plugins
and the WiX UI and Util extensions unchanged in their staging directories.
Other DLLs, including plugin names outside those directories, fail the hook.
Current installations still build the Python/Rust backend from source.

References

- https://docs.signpath.io/trusted-build-systems/github
- https://docs.signpath.io/artifact-configuration/syntax
- https://v2.tauri.app/distribute/sign/windows/
