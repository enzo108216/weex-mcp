from __future__ import annotations

import hashlib
import json
from typing import Any

MANIFEST_VERSION = 2
TOOL_CONTRACT_VERSION = "2"
_RUNTIME_PROFILES = frozenset({"standalone", "embedded", "broker_server", "default", "local_user"})
BOUND_ACCOUNT_RUNTIME_PROFILES = frozenset({"standalone", "embedded", "broker_server"})
_BROKER_TOOL_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "broker_oauth_generate_authorization_url": ("client_id", "redirect_uri"),
    "broker_oauth_exchange_code_for_api_key": ("client_id", "client_secret", "redirect_uri", "code", "code_verifier"),
}
_BROKER_OPTIONAL_ARGUMENTS = {"broker_oauth_generate_authorization_url": ("oauth_security",)}
_BOUNDARY_CANDIDATE_VERSIONS = {
    "package": "0.1.0",
    "tool_contract": "2",
    "manifest": "2",
    "output": "1",
    "prepare": "1",
    "request_description": "2",
    "transport_meta": "1",
    "grant": "2",
}
_SOURCE_CATALOG_DIGESTS = {
    "contract": "sha256:2c462bfb7694dc252e7c90c676701dc0482de9724aca378fca4f662e8065aa93",
    "partner": "sha256:7b8d50443adbf5992587f827d0f99515810b3ef4a6d829cf4e1b81021c321082",
    "spot": "sha256:e6835a8bdd983115c68e8a8afddf8e99461f7eb33a29bd15bd0a72e7712c516f",
}

# Reviewed implementation metadata for the coordinated MCP/Trader migration.
# This is deliberately excluded from the active v2 compatibility manifest.
BOUNDARY_CONTRACT_CANDIDATE = {
    "status": "CANDIDATE_NEEDS_IMPLEMENTATION",
    "schema_version": 2,
    "boundary_contract_digest": "sha256:73194dd0b1892f6050ca073be009cfaab60b92da033cf08fc852a041320027a0",
    "direct_tools_digest": "sha256:3a1bb1e3e1e042dbe1c63195608a490c48b7958a8590b99fdd0df5a7b6160f7a",
    "legacy_mapping_digest": "sha256:1ad4fede4ae9211dcd9e1e6d87ccffbe09b77eb183d71cadeb8cf0c63f9c1821",
    "inventory_digest": "sha256:f1a5ce38131aceac8492a364a8d5154e18188c63ebbc8ffe00fdb20bbebf7877",
    "matrix_digest": "sha256:dd4b579a7309561b431bac5b9ee96a904d3908ab79c51ea7117f4bf0d434c91b",
    "replacement_change_ids": ["BC-ERR-001", "BC-PARTNER-001"],
    "source_skill_baseline_commit": "0613fc9bb7593c5465780d795b6bf589f82944e7",
    "source_mcp_baseline_commit": "45c7bf5ae63db360cf6ec0e18d92806d3f416391",
    "source_openapi_main": "cc9b95b9db6e61c7e10176b5b70fb05b05b0146c",
}

SUPERSEDED_BOUNDARY_CONTRACT = {
    "schema_version": 1,
    "boundary_contract_digest": "sha256:07d3e11874c1f8956680b87e725061f486c9a001236bbf105b12be8dce2322a1",
    "package_version": "0.3.0",
    "grant_version": "1",
    "status": "SUPERSEDED",
}


def build_compatibility_manifest(
    *,
    package_version: str,
    runtime_profile: str,
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    if not isinstance(package_version, str) or not package_version.strip():
        raise ValueError("package_version must be a non-empty string.")
    if runtime_profile not in _RUNTIME_PROFILES:
        raise ValueError("runtime_profile is not recognized.")
    if not isinstance(tools, list):
        raise ValueError("tools must be a list.")

    names: list[str] = []
    schemas: list[dict[str, Any]] = []
    modules: set[str] = set()
    credential_modes: set[str] = set()
    delegated_authorization = False
    seen_names: set[str] = set()

    for tool in tools:
        if not isinstance(tool, dict):
            raise ValueError("Each tool must be an object.")
        name = tool.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("Each tool must have a non-empty name.")
        if name in seen_names:
            raise ValueError(f"Tool catalog contains duplicate tool name: {name}.")
        seen_names.add(name)

        input_schema = tool.get("inputSchema")
        output_schema = tool.get("outputSchema")
        if not isinstance(input_schema, dict) or not isinstance(output_schema, dict):
            raise ValueError(f"Tool {name} must declare inputSchema and outputSchema objects.")
        names.append(name)
        schemas.append(
            {
                "name": name,
                "inputSchema": input_schema,
                "outputSchema": output_schema,
            }
        )

        module = _tool_module(tool)
        if module is not None:
            modules.add(module)

        properties = input_schema.get("properties")
        if not isinstance(properties, dict):
            properties = {}
        delegated_authorization = delegated_authorization or "delegated_authorization" in properties
        credential_schema = properties.get("credential")
        if isinstance(credential_schema, dict):
            credential_modes.update(_credential_modes(credential_schema))

    _validate_broker_catalog(runtime_profile, tools)
    _validate_funding_wallet_broker_profiles(runtime_profile, tools)
    names.sort()
    schemas.sort(key=lambda item: item["name"])
    effective_trade_enabled = "trade" in modules
    _validate_runtime_profile(
        runtime_profile=runtime_profile,
        modules=modules,
        credential_modes=credential_modes,
        delegated_authorization=delegated_authorization,
        trade_enabled=effective_trade_enabled,
    )
    manifest: dict[str, Any] = {
        "manifest_version": MANIFEST_VERSION,
        "package_version": package_version,
        "tool_contract_version": TOOL_CONTRACT_VERSION,
        "runtime_profile": runtime_profile,
        "trade_enabled": effective_trade_enabled,
        "tools": names,
        "credential_modes": sorted(credential_modes),
        "delegated_authorization": delegated_authorization,
        "modules": sorted(modules),
        "tool_set_digest": _digest(names),
        "schema_digest": _digest(schemas),
    }
    manifest["manifest_digest"] = _digest(manifest)
    return manifest


def build_boundary_static_manifest(
    *,
    package_version: str,
    composition_kind: str,
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    if not isinstance(package_version, str) or not package_version:
        raise ValueError("package_version must be a non-empty string")
    if composition_kind not in _RUNTIME_PROFILES:
        raise ValueError("composition_kind is invalid")
    projections = []
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            raise ValueError("tool catalog contains an invalid entry")
        projections.append(
            {
                "name": tool["name"],
                "inputSchema": tool.get("inputSchema"),
                "outputSchema": tool.get("outputSchema"),
                "annotations": tool.get("annotations"),
                "_meta": tool.get("_meta"),
            }
        )
    _validate_broker_catalog(composition_kind, projections)
    _validate_funding_wallet_broker_profiles(composition_kind, projections)
    projections.sort(key=lambda item: item["name"])
    manifest: dict[str, Any] = {
        "status": "CANDIDATE_NEEDS_RELEASE_OWNER",
        "versions": {
            "package": package_version,
            "tool_contract": TOOL_CONTRACT_VERSION,
            "manifest": str(MANIFEST_VERSION),
            "broker_oauth": "2",
        } if composition_kind == "broker_server" else {
            **_BOUNDARY_CANDIDATE_VERSIONS,
            "package": package_version,
        },
        "package_version": package_version,
        "composition_kind": composition_kind,
        "tools": [item["name"] for item in projections],
        "input_schema_digest": _digest(
            [{"name": item["name"], "schema": item["inputSchema"]} for item in projections]
        ),
        "output_schema_digest": _digest(
            [{"name": item["name"], "schema": item["outputSchema"]} for item in projections]
        ),
        "annotations_digest": _digest(
            [{"name": item["name"], "annotations": item["annotations"]} for item in projections]
        ),
        "tool_meta_digest": _digest(
            [{"name": item["name"], "_meta": item["_meta"]} for item in projections]
        ),
    }
    if composition_kind != "broker_server":
        manifest.update({
            "boundary_contract_digest": BOUNDARY_CONTRACT_CANDIDATE[
                "boundary_contract_digest"
            ],
            "direct_tools_digest": BOUNDARY_CONTRACT_CANDIDATE["direct_tools_digest"],
            "legacy_mapping_digest": BOUNDARY_CONTRACT_CANDIDATE[
                "legacy_mapping_digest"
            ],
            "inventory_digest": BOUNDARY_CONTRACT_CANDIDATE["inventory_digest"],
            "matrix_digest": BOUNDARY_CONTRACT_CANDIDATE["matrix_digest"],
            "source_catalog_digests": dict(_SOURCE_CATALOG_DIGESTS),
            "credential_binding_version": 1,
            "grant_consumer_version": 2,
        })
    manifest["manifest_digest"] = _digest(manifest)
    return manifest


def _tool_module(tool: dict[str, Any]) -> str | None:
    metadata = tool.get("_meta")
    weex_metadata = metadata.get("com.weex/mcp") if isinstance(metadata, dict) else None
    module = weex_metadata.get("module") if isinstance(weex_metadata, dict) else None
    return module if isinstance(module, str) and module else None


def _validate_broker_catalog(profile: str, tools: list[dict[str, Any]]) -> None:
    if profile != "broker_server":
        if any(tool["name"].startswith("broker_oauth_") or _tool_module(tool) == "broker" for tool in tools):
            raise ValueError("Broker OAuth tools require the broker_server runtime profile.")
        return
    oauth_tools = [
        tool for tool in tools if _tool_module(tool) == "broker" or tool["name"].startswith("broker_oauth_")
    ]
    if len(oauth_tools) != len(_BROKER_TOOL_ARGUMENTS) or {tool["name"] for tool in oauth_tools} != _BROKER_TOOL_ARGUMENTS.keys():
        raise ValueError("broker_server runtime profile requires exactly the two Broker OAuth tools in the Broker module.")
    for tool in oauth_tools:
        name = tool["name"]
        arguments = _BROKER_TOOL_ARGUMENTS[name]
        schema = tool.get("inputSchema")
        if (
            _tool_module(tool) != "broker"
            or not isinstance(schema, dict)
            or not isinstance(tool.get("outputSchema"), dict)
            or schema.get("type") != "object"
            or schema.get("additionalProperties") is not False
            or not isinstance(properties := schema.get("properties", {}), dict)
            or properties.keys() != {*arguments, *_BROKER_OPTIONAL_ARGUMENTS.get(name, ())}
            or schema.get("required", []) != list(arguments)
        ):
            raise ValueError("broker_server runtime profile has an invalid Broker OAuth tool contract.")


def _validate_funding_wallet_broker_profiles(profile: str, tools: list[dict[str, Any]]) -> None:
    for tool in tools:
        name, module = tool["name"], _tool_module(tool)
        if name == "account_get_funding_balances" and (
            module != "account" or profile not in BOUND_ACCOUNT_RUNTIME_PROFILES
        ):
            raise ValueError("Funding balances require a bound Account composition.")
        if (name.startswith("wallet_") or module == "wallet") and (
            profile not in BOUND_ACCOUNT_RUNTIME_PROFILES or module != "wallet" or name != "wallet_transfer_self"
        ):
            raise ValueError("Wallet self-transfer requires a bound Wallet composition.")
        if (name.startswith("broker_management_") or module == "broker_management") and (
            profile != "broker_server" or module != "broker_management" or not name.startswith("broker_management_")
        ):
            raise ValueError("Broker management requires the broker_server management composition.")


def _validate_runtime_profile(
    *,
    runtime_profile: str,
    modules: set[str],
    credential_modes: set[str],
    delegated_authorization: bool,
    trade_enabled: bool,
) -> None:
    if runtime_profile == "default":
        return
    if runtime_profile in {"standalone", "broker_server"}:
        broker_modules = {"broker"} if runtime_profile == "broker_server" else set()
        base = {"market"} | broker_modules
        accepted = [base, base | {"account"}, base | {"account", "trade"}]
        accepted.extend(group | {"partner"} for group in tuple(accepted))
        if broker_modules:
            accepted.append(broker_modules)  # Existing OAuth-only embedding API.
        extensions = {"wallet", "broker_management"} if broker_modules else {"wallet"}
        if modules & extensions:
            valid_modules = "account" in modules and modules - extensions in accepted
        else:
            valid_modules = modules in accepted
    else:
        expected_modules = {"market", "account", "partner"}
        if trade_enabled:
            expected_modules.add("trade")
        valid_modules = modules - {"wallet"} == expected_modules if runtime_profile == "embedded" else modules == expected_modules
    if not valid_modules:
        raise ValueError(f"{runtime_profile} runtime profile modules do not match the effective tools.")
    if credential_modes:
        raise ValueError(f"{runtime_profile} runtime profile credential modes do not match the effective schemas.")
    if delegated_authorization:
        raise ValueError(f"{runtime_profile} runtime profile delegated authorization does not match the effective schemas.")


def _credential_modes(schema: dict[str, Any]) -> set[str]:
    modes: set[str] = set()
    candidates = [schema]
    one_of = schema.get("oneOf")
    if isinstance(one_of, list):
        candidates.extend(option for option in one_of if isinstance(option, dict))
    for candidate in candidates:
        properties = candidate.get("properties")
        type_schema = properties.get("type") if isinstance(properties, dict) else None
        mode = type_schema.get("const") if isinstance(type_schema, dict) else None
        if isinstance(mode, str) and mode:
            modes.add(mode)
    return modes


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"
