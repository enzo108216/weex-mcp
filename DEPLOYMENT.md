# WEEX MCP deployment

## Candidate boundary status

Version `0.1.0` is the unpublished first release candidate for all three
runtime modes. Its static manifest status is `CANDIDATE_NEEDS_RELEASE_OWNER`.
T18, production use, tags, and publication are not authorized by this status.

The historical proposal record is `CANDIDATE_NEEDS_IMPLEMENTATION`, with digest
`sha256:73194dd0b1892f6050ca073be009cfaab60b92da033cf08fc852a041320027a0`.
It is not active runtime behavior. The previous boundary is `SUPERSEDED`.

The reviewed narrowing policies are `BC-ERR-001` and `BC-PARTNER-001`.
The paired Skill requires the exact wheel SHA-256, installed file hashes,
and Embedded contract digests recorded in its `mcp-capability-mapping.json`.
Matching the version alone is insufficient. A mismatch fails closed; no
request-level fallback, shadow write, or dual send is allowed.

## Runtime compositions

| Composition | Effective catalog | Private boundary |
| --- | ---: | --- |
| Standalone MCP (`standalone`): stdio or HTTP | 20 listed; 32 with an account; +14 Trade, +1 Wallet | Partner requires a startup-bound account; HTTP requires a service token |
| Embedded Host (`embedded`): trusted Python library integration | 32 reads; +14 Trade, +1 Wallet | Trusted context, credential binding, and one-shot grant for writes |
| Broker Cloud Deployment (`broker_server`): HTTP or Broker embedding | 22 listed; 34 with private reads; +14 Trade, +1 Wallet, +8 Broker management | Broker Host supplies verified tenant, account and credential bindings; OAuth-only library entry still has two tools |

The 38-definition non-Partner registry is a library projection, not the basic
runtime catalog. Only `serve` consults `WEEX_MCP_PROFILE`; unset or
`default` keeps the basic Market catalog and its existing discovery identity.
The paired Skill always uses `build_embedded_service`. If a mode's Spot origin
is outside the Partner allowlist, only the Partner adapter becomes
unavailable; other tools keep their configured routes.

## Configuration

| Environment variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `WEEX_MCP_PROFILE` | No | `default` | HTTP mode: `standalone`, `broker_server`, or `default` (Market only) |
| `WEEX_SERVICE_AUTH_TOKEN` | Default/Standalone `serve`: yes; Broker `serve`: optional | empty | Bearer token for `/mcp`; at least 32 printable ASCII characters without whitespace |
| `WEEX_MCP_BIND_HOST` | No | `127.0.0.1` | Process or Compose bind address |
| `WEEX_MCP_PORT` | No | `8080` | Container/process listen port |
| `WEEX_MCP_HOST_PORT` | Compose: no | `8080` | Host-published port |
| `WEEX_MCP_CONTAINER_UID` / `WEEX_MCP_CONTAINER_GID` | Compose: no | `65532` / `65532` | Container runtime identity |
| `WEEX_TRADE_ENABLED` | No | `false` | Opt in to Trade when the runtime has a private account binding |
| `WEEX_WALLET_ENABLED` | No | `false` | Expose same-UID transfers in bound Standalone or Broker Host; Embedded sets `Settings(wallet_enabled=True)` |
| `WEEX_BROKER_MANAGEMENT_ENABLED` | No | `false` | Expose eight management tools only in a trusted Broker Host with verified account and credential bindings |
| `WEEX_MCP_STANDALONE_API_KEY`, `WEEX_MCP_STANDALONE_API_SECRET`, `WEEX_MCP_STANDALONE_API_PASSPHRASE` | Standalone private tools only | unset | Supply together from the process owner's secret configuration. Binds the process to one WEEX account. |
| `WEEX_ALLOWED_ORIGINS` | No | empty | Comma-separated exact HTTP(S) browser origins |
| `WEEX_MAX_REQUEST_BYTES` | No | `1048576` | Maximum request body size |
| `WEEX_MARKET_TIMEOUT_SECONDS` | No | `5` | Public Market timeout |
| `WEEX_MARKET_MAX_ATTEMPTS` | No | `3` | Idempotent Market GET attempts |
| `WEEX_MARKET_RETRY_BASE_DELAY_SECONDS` | No | `0.1` | Market retry base delay |
| `WEEX_ACCOUNT_TIMEOUT_SECONDS` | No | `5` | Private adapter timeout |
| `WEEX_SPOT_BASE_URL` | No | `https://api-spot.weex.com` | Deployment-selected Spot origin |
| `WEEX_FUTURES_BASE_URL` | No | `https://api-contract.weex.com` | Deployment-selected Futures origin |
| `WEEX_SERVER_NAME` | No | `weex-mcp` | Server name |
| `WEEX_AUDIT_LOG_FILE` | No | empty; Compose sets a container path | Redacted technical JSONL audit sink |

The service bearer token must never be stored in the image, repository, URL,
or command line.

## Run as a process

```bash
python -m pip install './weex_mcp-0.1.0-py3-none-any.whl[server]'
export WEEX_SERVICE_AUTH_TOKEN='replace-with-at-least-32-random-ascii-characters'
weex-mcp serve --workers 1
```

The process defaults to `127.0.0.1:8080`. `GET /healthz` is liveness and
`GET /readyz` is readiness. Invalid cloud settings stop startup with exit
code 2 before Uvicorn opens a socket.

## Run the container

```bash
docker build -t weex-mcp:local .
docker run --rm -p 127.0.0.1:8080:8080 \
  -e WEEX_SERVICE_AUTH_TOKEN='replace-with-at-least-32-random-ascii-characters' \
  weex-mcp:local
```

The image runs as a non-root numeric user. Its health check uses the same
`WEEX_MCP_PORT` as the server.

### One-command Compose startup

```bash
./scripts/docker-start.sh
```

On first run the script creates a mode-`0600` `.env` with one random service
bearer token, Trade off, port settings, and the audit path. Existing files are
never overwritten. The script does not create, read, or persist a WEEX API
credential.

For explicit configuration:

```bash
cp .env.example .env
docker compose up -d --build --wait
```

Fill `WEEX_SERVICE_AUTH_TOKEN` first. External exposure requires TLS,
firewall/network policy, request-body log suppression, and gateway controls.

## MCP and credential boundary

Default and Standalone `serve` require
`Authorization: Bearer <WEEX_SERVICE_AUTH_TOKEN>` for `POST /mcp`. In Broker
`serve`, the same check applies when a token is set.
Default HTTP serves Market only. Standalone lists Partner regardless of the
account configuration; a configured standalone process gives its local
stdio client, or an authenticated HTTP client, access to the startup-bound account.
Partner requests in standalone and Broker use the existing origin allowlist,
bind credentials as usual, and leave Partner permission decisions to WEEX.

For multi-tenant Broker, the trusted host creates
`AuthenticatedInvocationContext`, selects the account and route, and supplies
a credential binding resolved by its SecretProvider. The service token is
only a transport credential; private operations still require the verified
invocation context. A private tool never takes its signing credential or
credential reference in its arguments. OAuth client parameters and Broker
management passwords, Passphrases, and target API keys are operation inputs.

For Direct mutations in an embedded host:

1. Host-private prepare builds canonical arguments, preconditions, risk facts,
   reconciliation data, and binding digests.
2. The controlling Skill or user reviews those facts.
3. The Host issues a durable one-shot grant.
4. MCP dispatch performs final prepare, atomically claims the grant, invokes at
   most one write boundary, and finalizes the typed outcome.
5. For unknown or partial outcomes, the Host may call the library-only
   reconciler with the original PreparedMutation. MCP performs only typed
   Account reads and seals safe evidence; it does not expose a reconciliation
   tool or infer rejection/non-delivery from absence.

MCP dispatch is the only grant consumer. An unknown or partial result enters
review/reconciliation state and must not be blindly retried.

Standalone and Broker modes cannot enter this Trade workflow. Tools exposed
in those modes do not perform a Trade preview, consume a Trade grant, or run
Trade reconciliation. Caller credentials and upstream authorization still
apply to protected operations. Each Trade call submits the selected signed
request once. Use the receipt as evidence of the upstream response, not as an
independent readback. On timeout the result is unknown and is not retried.

For leverage in these modes, provide the explicit cross leverage or both
isolated leverage values (or all three values when required by the account).
The service does not query the missing side. For a single-order cancellation
with both IDs, the exchange order ID takes precedence. Spot single-order
reads also prefer the exchange order ID: they send one selector and validate
the receipt against it. Use explicit pages for order history within the upstream page limit;
full-position TP/SL uses market execution.

An embedded Host may implement `finalize_proven_rejection`, an optional
private grant-consumer hook with the same binding fields as `finalize` and
a versioned `rejection_proof`. MCP supplies it only for a verified denial
before order creation through its built-in HTTPS transport to an official live origin. A terminal rejection
label without that receipt does not prove non-creation. This hook adds
no public tool or response field.

### Broker OAuth embedding

Use `weex_mcp.broker.build_broker_oauth_service(settings=settings)`. An
`adapter` is optional. Broker OAuth is stateless in MCP; the embedding Broker
Host controls caller access, binds the flow and OAuth state to its owner,
validates the callback, and prevents callback replay.

- `broker_oauth_generate_authorization_url` takes `client_id` and
  `redirect_uri`. The Host may pass a complete `oauth_security` object with
  `state`, `code_verifier`, and `code_challenge`; omitting it generates that
  group. The result includes the authorization URL and the security group,
  including `code_challenge_method: "S256"`.
- After verifying the callback, the Host calls
  `broker_oauth_exchange_code_for_api_key` with `client_id`, `client_secret`,
  `redirect_uri`, `code`, and the matching `code_verifier`. On success
  `structuredContent.data.credential` contains `type: "plaintext"`,
  `api_key`, `api_secret`, and `api_passphrase`. The Host stores the credential.

Read successful data from `structuredContent` and keep it out of logs along
with request bodies. Keep the connection inside the Broker backend or use TLS
between trusted components. MCP does not expose an OAuth callback endpoint,
persist credentials, or automatically retry key creation. If key creation or
storage is uncertain, keep the callback consumed and reconcile in the Host.

### Broker OAuth serve configuration

Start the `0.1.0` candidate in Broker mode:

```bash
WEEX_MCP_PROFILE=broker_server weex-mcp serve
```

The command-line profile lists Market, the seven Partner queries and the two OAuth tools.
To enable private Account and Trade, the Broker Host calls
`build_broker_service(settings=settings, secret_provider=provider)` and
passes the resulting service and the Host's `context_factory` to
`build_asgi_app`. OAuth client settings are supplied per call. The Broker
Host manages callback state and credential storage.

When configured, `WEEX_SERVICE_AUTH_TOKEN` enables the existing bearer check.
When omitted, `serve` adds no bearer check. Keep this endpoint private to the
Broker backend, which controls access in either case.

### Funding, Wallet, and Broker management

Funding is included with the Account tools of a bound Standalone instance,
Embedded Host, or Broker Host. It uses the configured Spot origin and returns
exact decimal strings. The Embedded credential binding must authorize
`account.spot.get_funding_balances` and carry `accountDetails` permission evidence.

`WEEX_WALLET_ENABLED=true` adds one same-UID transfer tool in bound
Standalone and Broker Host. The Broker Host authorizes it through
`wallet.spot.transfer_self` in the verified context. An Embedded Host opts in
with `Settings(wallet_enabled=True)`, requires the same Host capability plus
`transfer` permission evidence, previews the exact transfer, and uses a
one-shot grant to submit it. Wallet is independent of Trade. A pending or
unknown Wallet outcome requires manual review; Wallet reconciliation records
that requirement without sending another request.

`WEEX_BROKER_MANAGEMENT_ENABLED=true` adds the eight management
tools to a Broker Host built with a SecretProvider and verified account
context. Both settings default to false. For Compose, put the Wallet
setting in the service environment file. The service bearer and OAuth client
credentials are not substitutes for the signed account credentials. The
Broker backend must authorize calls before supplying the bound context and
keep this service within the trusted backend. Disabling
either flag and restarting removes those tools.

Each call sends one signed Spot REST request to the configured origin. OpenAPI
enforces transfer permissions, Broker account ownership, and IP restrictions.
The Broker cross-UID permission differs between some OpenAPI docs and source
versions; verify the deployed contract before enabling writes. A transfer
submission ID is a receipt, not proof of arrival. Preserve the caller's
request ID to reconcile unknown results; MCP does not retry or read back.

Registration and Key creation return the complete approved credential values
only in `structuredContent`. The Broker Host must consume that result in a
trusted backend, control any model-facing projection, and avoid logging
request bodies, signatures or full results. MCP does not store these secrets.

## Audit and logging

If `WEEX_AUDIT_LOG_FILE` is set, the service writes one redacted technical
event for each Account, Partner, Trade, Wallet, or Broker management call.
The Broker Host owns OAuth flow auditing. Business responses do not carry
internal identity or audit payloads. Raw keys, secrets, passwords, passphrases, and credential
references must not enter logs.

The default Compose mount maps `./logs` to `/var/log/weex-mcp`. Protect,
rotate, and retain that directory according to deployment policy.

## Compatibility preflight

Read `_meta["com.weex/mcp"].compatibility` and
`boundaryStaticManifest` from `server/discover`. Validate:

- runtime/composition kind;
- exact tool names;
- `tool_set_digest`;
- `schema_digest`;
- `manifest_digest`;
- input/output/annotation/tool-metadata digests in the static manifest.

The active compatibility record is v2. The static boundary manifest is
`CANDIDATE_NEEDS_RELEASE_OWNER`; that label does not authorize publication.

## Retry and reconciliation

Only public idempotent Market GET transport failures receive bounded retry.
Private reads, permission probes, Broker adapter operations, and all mutation
writes are never automatically retried by MCP Core.

If a Direct write result is unknown, reconcile with the stable request
identity before considering another write. The Skill/Host owns the workflow,
UX, and durable state. MCP Core returns the typed outcome/template and provides
the Host-private read executor with an MCP-owned evidence digest.
Placement remains `UNRESOLVED` unless evidence can be tied to the original
dispatch. A matching client-supplied ID alone does not provide that link.

## Verification levels

Local evidence must be reported by level:

1. static contraction and schema checks;
2. focused unit tests;
3. full unit suite, Ruff, Mypy, and compile checks;
4. local entry-point startup;
5. sdist/wheel and installed-artifact checks;
6. separately authorized staging integration.

Lower levels do not imply higher levels. This source candidate does not claim
artifact, cross-version, staging, or release completion.

## Release checklist

1. Fix an exact commit and contract pair.
2. Build one `0.1.0` candidate artifact set from that commit outside the
   checkout.
3. Record the wheel and sdist hashes, installed file hashes, and manifest
   digests. Verify the paired Skill against that wheel and the Embedded
   contract. A rebuild, including after packaging metadata changes, needs its
   own artifact verification and matching pin.
4. Run full source, sdist, wheel, local startup, Registry-schema, Compose, and
   image verification.
5. Preserve the candidate artifact bytes.
6. Only after separate publication authorization, publish the exact artifact
   that passed verification.

A Git merge or an updated candidate pin does not publish the package.

## Rollback

Rollback is versioned and pair-wide. Roll back the MCP artifact, controlling
Skill/Host, compatibility manifest, and grant protocol as one compatible unit.
Do not fall back per request and do not dual-send.

Durable claimed or unknown grants remain review-required across rollback.
After Trader writes a reviewed mutation archive (audit version 3), earlier
Trader versions cannot read that journal. Preserve it intact during rollback.
Before any new Direct write, reconcile the prior request. No database or
external resource deletion is authorized by this document.
