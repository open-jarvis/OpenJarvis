# Code signing policy

OpenJarvis Windows desktop signing is being configured through the SignPath
Foundation program. The production certificate is pending technical review;
existing unsigned Windows releases do not gain a signature retroactively.
Test-certificate builds are for internal verification and are not published as
desktop releases.

Free code signing provided by [SignPath.io](https://signpath.io/), certificate by
[SignPath Foundation](https://signpath.org/).

## Responsibilities

- **Committers and reviewers:** collaborators with write, maintain, or admin
  access to the [OpenJarvis repository](https://github.com/open-jarvis/OpenJarvis).
  Changes from other contributors require a maintainer's review, including
  changes to build scripts and release workflows.
- **Signing approver:** [Elliot Slusky](https://github.com/ElliotSlusky).
  Production signing requests require explicit approval in SignPath.
- **CI submitter:** the `CI builds` technical account submits artifacts from
  GitHub Actions. It cannot approve production signing requests.

Maintainers must use multi-factor authentication for SignPath and GitHub access.

## Windows release signing

The desktop workflow builds first-party application binaries and EXE/MSI
installers from the public repository on GitHub-hosted runners. SignPath checks
the repository and workflow origin before signing. Production signing keys stay
in SignPath's hardware security module and are not available to CI runners.

The build verifies the returned Windows signature, certificate thumbprint, and
timestamp before using a signed file. Tauri updater signatures are generated
after Authenticode signing. Third-party binaries, including Ollama, NSIS/Tauri
plugins, and WiX extensions, retain their upstream bytes and any existing
signatures. OpenJarvis does not sign them with its project certificate.

## Privacy

See the [telemetry and external analytics policy](telemetry.md) for collection,
destinations, consent, and retention. Cloud inference and configured connectors
can transfer data to the services selected by the operator; their own privacy
policies also apply. See [channels and connectors](user-guide/channels-and-connectors.md)
and [security](user-guide/security.md) for configuration and access details.
