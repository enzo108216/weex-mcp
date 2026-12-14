# WEEX MCP

<!-- mcp-name: io.github.weex-labs/weex-mcp -->

WEEX MCP is a Python 3.11+ Model Context Protocol server and library for
WEEX Market, Account, Partner, Trade, and Broker operations.

Version `0.1.0` is the unpublished first release candidate. One distribution
supports three modes: Standalone MCP (`standalone`), Embedded Host
(`embedded`), and Broker Cloud Deployment (`broker_server`).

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

- Standalone lists 13 Market and 7 Partner tools. A configured account adds
  12 Account tools, including Funding. Trade and Wallet are separate opt-ins.
- Embedded exposes 32 read tools, including Funding, and 46 with Trade enabled.
  Wallet adds one tool. Trade and Wallet use the Host's preview and execution grants.
- Broker adds two OAuth tools. A trusted Broker Host can add Account (including
  Funding), Trade, Wallet, and Broker management with verified account bindings.
- Private calls use the signing account and routes selected by the deployment
  or Host. Tool arguments do not select another signing credential.

## Candidate MCP/Trader boundary contract

The historical proposal record is `CANDIDATE_NEEDS_IMPLEMENTATION`, with digest
`sha256:73194dd0b1892f6050ca073be009cfaab60b92da033cf08fc852a041320027a0`.
It is excluded from active compatibility v2 and is not active runtime behavior.
The previous boundary is `SUPERSEDED`. The current static manifest status is
`CANDIDATE_NEEDS_RELEASE_OWNER`. Publication, T18, and production use are
not authorized by this status.

The reviewed narrowing policies are `BC-ERR-001` and `BC-PARTNER-001`.
The paired Skill pins the exact candidate wheel hash, installed file hashes,
and Embedded contract digests in `mcp-capability-mapping.json` under
`skills/weex-trader-skill/references/` in the matching WEEX Agent Skills
checkout. Another wheel labeled `0.1.0` does not satisfy that pin. From the
matching checkout, verify the fixed pair with:

```bash
python3 skills/weex-trader-skill/scripts/verify_mcp_boundary_pair.py --mcp-root <this-checkout>
```

## Installation

Install the verified local candidate wheel from the directory that contains
it. When installing for the paired Skill, use the wheel specified by its pin:

```bash
python -m pip install './weex_mcp-0.1.0-py3-none-any.whl'
```

For HTTP serving, install the same wheel with the `server` extra instead:

```bash
python -m pip install './weex_mcp-0.1.0-py3-none-any.whl[server]'
```

After publication, use `python -m pip install weex-mcp`, or
`python -m pip install 'weex-mcp[server]'` for HTTP serving.

For source development:

```bash
python -m pip install -e '.[dev,server]'
```

## Runtime modes

Only Embedded hosts use the Trade workflow: preview preparation, execution
grants, and reconciliation. Standalone and Broker Trade calls sign and
submit one request, with no preview, grant, readback, or write retry. A
successful call returns the upstream receipt; it does not establish final
execution. The two Broker OAuth tools follow their separate OAuth contract.

Standalone and Broker list the seven Partner queries by mode. They still
require a bound account to sign the request, with no Partner permission probe.
WEEX decides whether the bound key can use the query. The Partner origin
allowlist and existing embedded behavior remain in force.

### Standalone MCP (`standalone`)

```bash
weex-mcp stdio
```

Stdio uses the standalone mode. To serve it over HTTP:

```bash
export WEEX_SERVICE_AUTH_TOKEN='replace-with-at-least-32-random-ascii-characters'
WEEX_MCP_PROFILE=standalone weex-mcp serve --port 8080 --workers 1
```

Leaving the HTTP profile unset or setting it to `default` preserves the
Market-only catalog and its existing discovery identity. HTTP binds to
`127.0.0.1` by default, with health endpoints at `/healthz` and `/readyz`.

For private use, set all three startup variables `WEEX_MCP_STANDALONE_API_KEY`,
`WEEX_MCP_STANDALONE_API_SECRET`, and `WEEX_MCP_STANDALONE_API_PASSPHRASE`
from the process owner's secret configuration. Each instance uses one
account. Set `WEEX_TRADE_ENABLED=true` to also expose its Trade tools.
HTTP callers that hold the service token can use that configured account;
keep this token within the intended client boundary.

The bound account can query Funding balances through
`account_get_funding_balances`. Set `WEEX_WALLET_ENABLED=true` to expose
`wallet_transfer_self` for transfers within that same UID. Wallet is off by
default and is independent of Trade.

For a custom ASGI application with only public tools, use
`weex_mcp.service.build_default_service()` and pass its result to
`weex_mcp.asgi_app.build_asgi_app(service=service)`.

### Embedded host (`embedded`)

A trusted Python host uses `weex_mcp.local.build_embedded_service` and
supplies its own SecretProvider, authenticated invocation context, and
GrantConsumer for Trade or Wallet writes. Funding requires
`account.spot.get_funding_balances` and `accountDetails` evidence in the
credential binding. Opt in to Wallet with `Settings(wallet_enabled=True)`;
its grant is independent of `trade_enabled` and requires `wallet.spot.transfer_self`
and `transfer` permission evidence. Wallet preview binds the same-account
source and destination, coin, exact decimal amount, and optional `biz_id`.
An unknown or pending Wallet result requires manual review. Preserve the
business ID for that review and do not retry the transfer automatically.
The paired official Skill uses `build_embedded_service` regardless of the
HTTP profile. The old Local User builder (`build_local_user_service`) retains
its discovery identity for prior candidate pins.

`weex_mcp.local.describe_request` is a library-only API for redacted,
side-effect-free request descriptions. Pass `runtime_profile="embedded"` to
describe an embedded tool call with the matching input schema. It is not an
MCP tool and does not read Host secrets or open a network connection.

### Broker Cloud Deployment (`broker_server`)

Embed the two tools with `weex_mcp.broker.build_broker_oauth_service`. OAuth
client parameters are passed per request. The Broker Host controls access,
validates callbacks, and stores credentials. See the
[Broker OAuth contract](DEPLOYMENT.md#broker-oauth-embedding).

To list Market, Partner and the two Broker OAuth tools:

```bash
WEEX_MCP_PROFILE=broker_server weex-mcp serve
```

To add the private base tools, compose
`weex_mcp.broker.build_broker_service(settings=settings, secret_provider=provider)`
with `build_asgi_app(service=service, context_factory=verified_context)`.
The Broker host must verify the caller before supplying the tenant, account,
and credential binding. The service token alone does not grant access to
private tools. The bound account includes Funding balances. Trade is
separately enabled by the host. Set `WEEX_WALLET_ENABLED=true` in the Host's
settings and grant `wallet.spot.transfer_self` in its verified context for
same-UID transfers. Set `WEEX_BROKER_MANAGEMENT_ENABLED=true` in
the Host's settings to add the eight account, Key, and transfer tools. The
plain CLI and OAuth-only embedding do not expose them.
See [Broker deployment](DEPLOYMENT.md#broker-oauth-serve-configuration).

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
| Account | 11 + Funding in the three bound modes | Trusted Host context and credential binding |
| Partner | 7 | Read-only queries using the bound account |
| Trade | 14 | One signed call in direct modes; embedded uses the Host-private workflow |
| Wallet | 1 | Explicit opt-in in the three bound modes; an execution grant is required in Embedded |
| Broker OAuth | 2 | Explicit Broker embedding or Broker `serve` profile |
| Broker management | 8 | Bound Broker Host; explicit opt-in |

The 14 Direct tools cover order placement/cancel, leverage, margin mode, batch
operations, open-order cancellation, conditional orders, TP/SL, position
close, position margin, and auto-append margin.

## Credential and authorization boundary

Private Account, Partner, Trade, Wallet, and Broker management inputs contain
business arguments. The Host creates an
authenticated invocation context and supplies a trusted credential binding.
MCP Core resolves the binding through the injected SecretProvider; callers
cannot select the signing credential in tool JSON. A Broker management
password, Passphrase, or target API Key is an operation parameter. Successful
registration and Key creation send full credential fields only through
`structuredContent`; the Broker Host must keep this data out of model context
and logs. See [Broker management deployment](DEPLOYMENT.md#funding-wallet-and-broker-management).

Embedded Trade and Wallet use the same execution flow:

1. The Host calls private prepare and presents the returned canonical facts and
   risk to the controlling Skill or user.
2. The Host stores an issued one-shot grant bound to the principal, account,
   tool, prepared artifact, and execution binding.
3. The public tool dispatch atomically claims the grant, repeats preparation,
   sends at most one write, and records the outcome.
4. Unknown or partial results require reconciliation before another write.

Host-private Trade reconciliation consumes the original digest-bound
`PreparedMutation`, performs only action-aware Account reads, and returns
closed typed evidence with an MCP-owned evidence digest. It is a library API,
not an MCP tool, and it never infers rejection or non-delivery from absence.
Wallet reconciliation records manual-review evidence and performs no network calls.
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
- `grant_consumer_unconfigured`: the Embedded Host exposed Trade tools
  without a durable grant store.
- `module_disabled`: Trade is off in the selected private composition.
- Unknown or partial write result: reconcile by stable request identity before
  considering another write.
- HTTP 401: supply `WEEX_SERVICE_AUTH_TOKEN`; it is not a WEEX API key.
- Container readiness failure: inspect `/readyz`, ports, and
  `docker compose config`.

Known external defects are recorded in
[KNOWN_ISSUES.md](KNOWN_ISSUES.md).

## Operational boundary

MCP Core owns protocol handling, tool contracts, trusted context, request
signing and dispatch, receipt handling, and technical audit. In Embedded
mode it also prepares Trade and Wallet facts, consumes one-shot grants, and builds
read-only reconciliation evidence.

The Host or Skill owns policy, user interaction, secret storage, grant
issuance, reconciliation UX and durable state, TLS, gateway policy, monitoring, rate
limiting, rollout, and release approval. This repository does not provide a
Broker Host.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).
Upstream repository: `https://github.com/weex-labs/weex-mcp`.
