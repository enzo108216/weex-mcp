# WEEX MCP

<!-- mcp-name: io.github.weex-labs/weex-mcp -->

WEEX MCP is a Python 3.11+ Model Context Protocol implementation for WEEX
public market data and Host-composed private account, Partner, and trading
operations.

Version `0.3.14` is an unpublished candidate. The same wheel supports
Trader's Local User runtime and the Broker OAuth service. T18 and production
use are not authorized.

## Contents

- [Capabilities](#capabilities)
- [Installation](#installation)
- [Runtime modes](#runtime-modes)
- [Client configuration](#client-configuration)
- [Protocol compatibility](#protocol-compatibility)
- [Tool catalog](#tool-catalog)
- [Credential and authorization boundary](#credential-and-authorization-boundary)
- [Project layout](#project-layout)
- [Development and verification](#development-and-verification)
- [Troubleshooting](#troubleshooting)
- [Operational boundary](#operational-boundary)

## Capabilities

- Basic `build_default_service`, stdio, and HTTP serve expose 13 public Market
  tools. A Trade environment flag does not add private tools to those entry
  points.
- Local User with Trade off exposes 31 read tools: 13 Market, 11 Account, and
  7 Partner.
- A fully composed Local User Host with Trade on exposes 45 tools: the 31 read
  tools plus 14 Direct mutation tools.
- The library registry without Partner has 38 definitions. This is a library
  projection, not the basic runtime catalog.
- The Broker composition exposes two OAuth tools. Default HTTP, stdio,
  and Local User do not expose them.
- Private tools accept no public credential, confirmation, environment, or
  delegated-reference fields. A trusted Host supplies identity, account,
  credential, and execution-grant bindings out of band.
- Responses use typed business projections. Transport metadata remains in MCP
  top-level metadata; technical audit data is written only to the configured
  audit sink.

## Candidate MCP/Trader boundary contract

The tracked cross-repository proposal record remains
`CANDIDATE_NEEDS_IMPLEMENTATION` with boundary digest
`sha256:6e09f652bf7d640b66b5c747133f1050abc2b632fc1dc901d4b2bb339b9d5f77`.
That proposal marker is excluded from active compatibility v2. It is
not active runtime behavior. The active static manifest status is
`CANDIDATE_NEEDS_RELEASE_OWNER`; it identifies an approved local candidate and
does not authorize publication. Boundary v1
`sha256:07d3e11874c1f8956680b87e725061f486c9a001236bbf105b12be8dce2322a1`
and package `0.3.0` are `SUPERSEDED`, not published. Package `0.3.1` is a
rejected unpublished artifact candidate and must not be pinned or published.
This source branch implements T5-T11, the grant-v2 correction, and the
Host-private reconciliation boundary; artifact, cross-version, staging, and
release gates remain separate.

The reviewed narrowing policies include `BC-ERR-001` and
`BC-PARTNER-001`. The machine contract and 79-capability field-source
evidence are in `skills/weex-trader-skill/references/` in the matching WEEX
Agent Skills checkout. From that checkout, verify the fixed pair with:

```bash
python3 skills/weex-trader-skill/scripts/verify_mcp_boundary_pair.py --mcp-root <this-checkout>
```

## Installation

Install the verified local wheel from the directory that contains it:

```bash
python -m pip install './weex_mcp-0.3.14-py3-none-any.whl'
```

For HTTP serving, install the same wheel with the `server` extra instead:

```bash
python -m pip install './weex_mcp-0.3.14-py3-none-any.whl[server]'
```

For published versions, use `python -m pip install weex-mcp`, or
`python -m pip install 'weex-mcp[server]'` for HTTP serving.

For source development:

```bash
python -m pip install -e '.[dev,server]'
```

## Runtime modes

### Default stdio transport

```bash
weex-mcp stdio
```

The default stdio catalog is public-only and contains 13 Market tools.

### Embedded service

```python
from weex_mcp.service import build_default_service

service = build_default_service()
```

Applications can expose the service through ASGI:

```python
from weex_mcp.asgi_app import build_asgi_app

app = build_asgi_app(service=service)
```

### Local User composition

A trusted local Host uses `weex_mcp.local.build_local_user_service` and
injects its own SecretProvider, authenticated invocation context, private
adapters, and GrantConsumer. Trade-off exposes 31 tools; Trade-on exposes 45.

`weex_mcp.local.describe_request` is a library-only API for redacted,
side-effect-free request descriptions. It is not an MCP tool and does not read
Host secrets or open a network connection.

### Broker OAuth composition

Embed the two tools with `weex_mcp.broker.build_broker_oauth_service`. OAuth
client parameters are passed per request. The Broker Host controls access,
validates callbacks, and stores credentials. See the
[Broker OAuth contract](DEPLOYMENT.md#broker-oauth-embedding).

### Standalone HTTP service

Leaving `WEEX_MCP_PROFILE` unset or setting it to `default` exposes the 13
Market tools and requires `WEEX_SERVICE_AUTH_TOKEN`:

```bash
export WEEX_SERVICE_AUTH_TOKEN='replace-with-at-least-32-random-ascii-characters'
weex-mcp serve --port 8080 --workers 1
```

The process binds to `127.0.0.1` by default. Health endpoints are
`/healthz` and `/readyz`.

To serve only the two Broker OAuth tools:

```bash
WEEX_MCP_PROFILE=broker_server weex-mcp serve
```

No storage factory or OAuth client environment variables are required.
`WEEX_SERVICE_AUTH_TOKEN` is optional and enforced when configured. This
profile applies only to `serve`. See [Broker deployment](DEPLOYMENT.md#broker-oauth-serve-configuration).

### Docker Compose

```bash
./scripts/docker-start.sh
```

The script creates a private `.env` with one random service bearer token,
keeps Trade off, starts the container, and waits for readiness. It never
creates or stores a WEEX API credential.

To bind all IPv4 interfaces:

```bash
WEEX_MCP_BIND_HOST=0.0.0.0 ./scripts/docker-start.sh
```

To bind one host interface:

```bash
WEEX_MCP_BIND_HOST=192.168.1.20 ./scripts/docker-start.sh
```

See [DEPLOYMENT.md](DEPLOYMENT.md)
for configuration and rollback details.

## Client configuration

### Codex

```toml
[mcp_servers.weex]
command = "weex-mcp"
args = ["stdio"]
```

### Claude Code

```json
{
  "mcpServers": {
    "weex": {
      "command": "weex-mcp",
      "args": ["stdio"]
    }
  }
}
```

HTTP clients connect to `/mcp` and send the configured Bearer token. External
connections require TLS and request-body log suppression.

## Protocol compatibility

The service supports legacy initialize negotiation for `2025-06-18` and
`2025-11-25`, plus the current `2026-07-28` stateless contract.

`server/discover` includes active compatibility v2 and the candidate static
boundary manifest. Hosts should validate tool names, `tool_set_digest`,
`schema_digest`, and `manifest_digest`; a mismatch fails closed.

## Tool catalog

| Module | Count | Access |
| --- | ---: | --- |
| Market | 13 | Public reads |
| Account | 11 | Trusted Host context and credential binding |
| Partner | 7 | Local User read-only composition |
| Trade | 14 | Direct mutation plus Host-private prepare/reconcile and one-shot grant |
| Broker OAuth | 2 | Explicit Broker embedding or Broker `serve` profile |

The 14 Direct tools cover order placement/cancel, leverage, margin mode, batch
operations, open-order cancellation, conditional orders, TP/SL, position
close, position margin, and auto-append margin.

## Credential and authorization boundary

Private Account, Partner, and Trade input schemas contain only business arguments. The Host creates an
authenticated invocation context and supplies a trusted credential binding.
MCP Core resolves the binding through the injected SecretProvider; callers
cannot submit plaintext keys or references in tool JSON.

Trade execution follows this boundary:

1. The Host calls private prepare and presents the returned canonical facts and
   risk to the controlling Skill or user.
2. The Host stores an issued one-shot grant bound to the principal, account,
   tool, prepared artifact, and execution binding.
3. The public Direct tool dispatch performs final prepare, atomically claims
   the grant, crosses at most one write boundary, and finalizes the terminal
   outcome.
4. Unknown or partial results require reconciliation before another write.

Host-private reconciliation consumes the original digest-bound
`PreparedMutation`, performs only action-aware Account reads, and returns
closed typed evidence with an MCP-owned evidence digest. It is a library API,
not an MCP tool, and it never infers rejection or non-delivery from absence.
Order placement remains `UNRESOLVED` without evidence tied to that dispatch.
A matching client order or algo ID can identify an observed order but can be
reused and does not establish which dispatch created it.

MCP dispatch is the only grant consumer. The Skill owns policy, explanation,
confirmation UX, intent state, and grant issuance; it does not claim grants or
construct success results.

## Project layout

```text
src/weex_mcp/       Core service, transports, adapters, schemas, and tools
tests/              Unit, protocol, package, and boundary tests
scripts/            Docker startup helper
Dockerfile          Non-root production image definition
compose.yaml        Local/development HTTP composition
DEPLOYMENT.md       Configuration, verification, and rollback contract
KNOWN_ISSUES.md     Confirmed external defects and retest boundaries
```

## Development and verification

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m compileall -q src tests scripts
ruff check src tests scripts
mypy src/weex_mcp
```

Artifact and installed-wheel checks are release-candidate work and do not turn
this branch into a published release.

## Troubleshooting

- `unauthorized`: the trusted Host did not provide a complete private
  invocation context.
- `grant_consumer_unconfigured`: the Host exposed Direct tools without a
  durable grant store.
- `module_disabled`: Trade is off in the selected private composition.
- Unknown or partial write result: reconcile by stable request identity before
  considering another write.
- HTTP 401: supply `WEEX_SERVICE_AUTH_TOKEN`; it is not a WEEX API key.
- Container readiness failure: inspect `/readyz`, ports, and
  `docker compose config`.

Known external defects are recorded in
[KNOWN_ISSUES.md](KNOWN_ISSUES.md).

## Operational boundary

MCP Core owns protocol handling, static contracts, trusted-context enforcement,
prepare/digest construction, one-shot grant consumption, action-aware
reconciliation reads and evidence digests, adapter invocation, typed outcome
projection, transport metadata, and technical audit emission.

The Host or Skill owns policy, user interaction, secret storage, grant
issuance, reconciliation UX and durable state, TLS, gateway policy, monitoring, rate
limiting, rollout, and release approval. This repository does not provide a
Broker Host.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).
Upstream repository: `https://github.com/weex-labs/weex-mcp`.
