# WEEX MCP deployment

## Candidate boundary status

The tracked cross-repository proposal record remains
`CANDIDATE_NEEDS_IMPLEMENTATION` with boundary digest
`sha256:c7fd3f249b7b523cb77ba3a37935361043f389c9dddff46ff472ea4134a8de9c`.
That proposal marker is not active runtime behavior. This source branch
contains MCP Core T5-T11 and the approved local `0.3.7` repair candidate with
grant v2 and Host-private reconciliation. Boundary v1 and package `0.3.0`
are `SUPERSEDED`; package `0.3.1` is a rejected unpublished artifact candidate.
The prior `0.3.2` artifact remains available for local comparison. The active static manifest status is
`CANDIDATE_NEEDS_RELEASE_OWNER`; artifact, cross-version, staging, and release
gates remain separate. The candidate is unpublished, and T18, production,
push, tag, and publish remain not authorized.

The reviewed narrowing policies are `BC-ERR-001` and `BC-PARTNER-001`.
Old/new MCP and Trader combinations must fail closed; no request-level
fallback, shadow write, or dual send is allowed.

## Runtime compositions

| Composition | Effective catalog | Private boundary |
| --- | ---: | --- |
| Default, stdio, basic serve | 13 Market | Public-only |
| Local User, Trade off | 31 | Trusted context and credential binding |
| Local User, Trade on | 45 | 31 reads plus 14 Direct mutations and a GrantConsumer |

The 38-definition non-Partner registry is a library projection, not the basic
runtime catalog. Broker private/OAuth capability is unavailable.

## Required cloud configuration

| Environment variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `WEEX_SERVICE_AUTH_TOKEN` | Cloud: yes | empty | Bearer token for `/mcp`; at least 32 printable ASCII characters without whitespace |
| `WEEX_MCP_BIND_HOST` | No | `127.0.0.1` | Process or Compose bind address |
| `WEEX_MCP_PORT` | No | `8080` | Container/process listen port |
| `WEEX_MCP_HOST_PORT` | Compose: no | `8080` | Host-published port |
| `WEEX_MCP_CONTAINER_UID` / `WEEX_MCP_CONTAINER_GID` | Compose: no | `65532` / `65532` | Container runtime identity |
| `WEEX_TRADE_ENABLED` | No | `false` | Used only by a private composition that actually registers Direct tools |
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
python -m pip install 'weex-mcp[server]'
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

`POST /mcp` requires `Authorization: Bearer <WEEX_SERVICE_AUTH_TOKEN>` in
cloud mode. Basic HTTP and stdio remain public Market-only.

Private Account, Partner, and Trade tools are library compositions. A trusted
Host creates `AuthenticatedInvocationContext`, selects the account and route,
and supplies a credential binding resolved by its SecretProvider. No MCP tool
argument may contain credential material or a credential reference.

For Direct mutations:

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

## Audit and logging

If `WEEX_AUDIT_LOG_FILE` is set, the service writes one redacted technical
event for each private tool call. Business responses do not carry internal
identity or audit payloads. Raw keys, secrets, passphrases, and credential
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

Version `0.3.7` is unpublished; `0.3.1` is a rejected unpublished artifact
candidate and `0.3.0` remains an unpublished superseded candidate.

1. Fix an exact commit and contract pair.
2. From the fixed grant-v2 source commit, build one candidate artifact set outside
   the checkout.
3. Record wheel/sdist hashes plus every manifest digest.
4. Run full source, sdist, wheel, local startup, Registry-schema, Compose, and
   image verification.
5. Preserve the candidate artifact bytes.
6. Only after separate publication authorization, publish the exact artifact
   that passed verification.

Do not rebuild and claim byte identity, reuse a version number, push a tag, or
publish from this implementation authorization.

## Rollback

Rollback is versioned and pair-wide. Roll back the MCP artifact, controlling
Skill/Host, compatibility manifest, and grant protocol as one compatible unit.
Do not fall back per request and do not dual-send.

Durable claimed or unknown grants remain review-required across rollback.
Before any new Direct write, reconcile the prior request. No database or
external resource deletion is authorized by this document.
