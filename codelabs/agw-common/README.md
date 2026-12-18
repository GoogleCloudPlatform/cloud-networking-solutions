# Shared Agent Gateway Codelab Assets (`agw-common`)

Versioned, story-agnostic workloads shared across the Google Cloud Agent Gateway
(`agw-*`) codelab series.

## Versions

| Version | Path | Status | Stability contract |
| :--- | :--- | :--- | :--- |
| **v1** | [`v1/`](v1/README.md) | Current | Strictly additive; existing env vars, HTTP routes, and MCP pack tool names are never removed or renamed. |

## Versioning Policy

- **Pin to a version directory:** Codelabs sparse-checkout a specific version
  path (for example `codelabs/agw-common/v1`) into a local `agw-common/`
  directory so downstream labs remain isolated from future breaking releases.
- **Additive updates stay in `v1/`:** New optional environment variables
  (defaulting to off), new MCP data packs, bug fixes, and compatible security or
  dependency updates land in `v1/`.
- **Breaking changes move to `v2/`:** Any change that removes or renames an
  environment variable, alters an HTTP route contract, changes an existing MCP
  pack schema/tool name, or bumps to an incompatible major SDK release goes into
  a new version directory (`v2/`) so published `v1` labs continue to run
  unchanged.
