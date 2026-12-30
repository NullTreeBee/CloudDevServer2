# CloudDevServer 2.0

A self-hosted, mobile-first cloud development platform. The goal is to run and
manage a private AWS development workspace using only a phone, without requiring
a GitHub account, laptop, local Terraform installation or permanent AWS API key.

**Status: early development; not installable yet.** The first commit implements
the portable configuration and lifecycle rules and ports two existing workspace
components. It does not provision AWS resources, expose a controller, or perform
deployments.

## Intended experience

- One-time AWS authorization in a mobile browser; then a guided setup wizard.
- Install, start, stop, configure, update, back up, restore, rebuild and destroy
  the workspace from the controller, even when compute is stopped.
- Access OpenCode, VS Code, Shellfish/SSH, files and previews privately over
  Tailscale. AI providers are configurable; Ergo is opt-in.
- Review a plan before mutations, track progress after closing the app, and
  recover from a failed update without a laptop.
- A phone-friendly CLI is optional and uses the same management API.
- GitHub is optional for users' source control and for this project's development,
  not a deployment or runtime dependency.

## Architecture

![Target architecture for CloudDevServer 2.0](docs/architecture.png)

Target architecture, not deployed. The public HTTPS controller shell would
require explicit security review before enabling it; all management operations
must authenticate, and development services remain private.

See [architecture and roadmap](docs/architecture.md) for the boundaries,
security requirements, acceptance criteria and implementation sequence.

## Development

Python 3.12+; the initial tests use only the standard library:

```sh
python3 -m unittest discover -s tests -v
```

V2 is developed separately from CloudDevServer V1. Do not reuse V1's resource
names, deployment roles, state keys, credentials or controller identity. No
automated deployment workflows are enabled here.

## Source reuse

The local runtime meter and Ergo token helper, and their corresponding tests,
were ported from NullTreeBee/CloudDevServer at commit
9de0143c059a08cfec70ad7508092b3b78eb7966. They are not wired into a V2
installation yet.
