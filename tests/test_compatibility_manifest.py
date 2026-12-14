from __future__ import annotations

import copy
import hashlib
import inspect
import json
import pathlib
import re
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
DIGEST_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")


def _canonical_digest(value):
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _discover(service, *, protocol_version=None):
    response = service.handle_jsonrpc(
        {"jsonrpc": "2.0", "id": "discover", "method": "server/discover", "params": {}},
        protocol_version=protocol_version,
    )
    return response, response["result"]["_meta"]["com.weex/mcp"]["compatibility"]


def _broker_tools():
    return [
        {
            "name": name,
            "inputSchema": {
                "type": "object",
                "properties": {
                    **{field: {"type": "string"} for field in fields},
                    **optional,
                },
                "required": list(fields),
                "additionalProperties": False,
            },
            "outputSchema": {"type": "object"},
            "_meta": {"com.weex/mcp": {"module": "broker", "permission": permission}},
        }
        for name, fields, optional, permission in (
            ("broker_oauth_generate_authorization_url", ("client_id", "redirect_uri"),
             {"oauth_security": {"type": "object"}}, "NONE"),
            ("broker_oauth_exchange_code_for_api_key",
             ("client_id", "client_secret", "redirect_uri", "code", "code_verifier"), {}, "CREATE_API_KEY"),
        )
    ]


class CompatibilityManifestTests(unittest.TestCase):
    def test_boundary_contract_candidate_metadata_is_pinned_but_not_active(self):
        from weex_mcp.compatibility import (
            BOUNDARY_CONTRACT_CANDIDATE,
            SUPERSEDED_BOUNDARY_CONTRACT,
            build_compatibility_manifest,
        )
        from weex_mcp.tool_registry import build_default_registry

        self.assertEqual(
            BOUNDARY_CONTRACT_CANDIDATE,
            {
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
            },
        )
        self.assertEqual(
            SUPERSEDED_BOUNDARY_CONTRACT,
            {
                "schema_version": 1,
                "boundary_contract_digest": "sha256:07d3e11874c1f8956680b87e725061f486c9a001236bbf105b12be8dce2322a1",
                "package_version": "0.3.0",
                "grant_version": "1",
                "status": "SUPERSEDED",
            },
        )
        active = build_compatibility_manifest(
            package_version="0.2.0",
            runtime_profile="default",
            tools=build_default_registry(enabled_modules={"market"}).list_tools(),
        )
        self.assertNotIn("boundary_contract_candidate", active)
        self.assertEqual(active["manifest_version"], 2)
        self.assertEqual(active["tool_contract_version"], "2")

    def test_manifest_is_deterministic_and_only_schema_changes_schema_digest(self):
        from weex_mcp.compatibility import build_compatibility_manifest
        from weex_mcp.tool_registry import build_default_registry

        self.assertNotIn("trade_enabled", inspect.signature(build_compatibility_manifest).parameters)
        tools = build_default_registry(
            enabled_modules={"market", "account"},
        ).list_tools()
        first = build_compatibility_manifest(
            package_version="0.2.0",
            runtime_profile="default",
            tools=list(reversed(tools)),
        )
        second = build_compatibility_manifest(
            package_version="0.2.0",
            runtime_profile="default",
            tools=copy.deepcopy(tools),
        )

        self.assertEqual(first, second)
        self.assertEqual(first["manifest_version"], 2)
        self.assertEqual(first["tool_contract_version"], "2")
        self.assertEqual(first["runtime_profile"], "default")
        self.assertEqual(first["credential_modes"], [])
        self.assertEqual(first["modules"], ["account", "market"])
        self.assertFalse(first["delegated_authorization"])
        self.assertEqual(first["tools"], sorted(first["tools"]))
        for field in ("tool_set_digest", "schema_digest", "manifest_digest"):
            self.assertRegex(first[field], DIGEST_PATTERN)

        prose_only = copy.deepcopy(tools)
        prose_only[0]["title"] = "Changed title only"
        prose_only[0]["description"] = "Changed description only"
        prose_manifest = build_compatibility_manifest(
            package_version="0.2.0",
            runtime_profile="default",
            tools=prose_only,
        )
        self.assertEqual(prose_manifest, first)

        schema_changed = copy.deepcopy(tools)
        schema_changed[0]["inputSchema"]["properties"]["compatibility_probe"] = {
            "type": "string"
        }
        changed_manifest = build_compatibility_manifest(
            package_version="0.2.0",
            runtime_profile="default",
            tools=schema_changed,
        )
        self.assertEqual(changed_manifest["tool_set_digest"], first["tool_set_digest"])
        self.assertNotEqual(changed_manifest["schema_digest"], first["schema_digest"])
        self.assertNotEqual(changed_manifest["manifest_digest"], first["manifest_digest"])

        market_only = build_compatibility_manifest(
            package_version="0.2.0",
            runtime_profile="default",
            tools=build_default_registry(enabled_modules={"market"}).list_tools(),
        )
        self.assertFalse(market_only["trade_enabled"])

    def test_duplicate_tools_and_manifest_tampering_fail_digest_contract(self):
        from weex_mcp.compatibility import build_compatibility_manifest
        from weex_mcp.tool_registry import build_default_registry

        tools = build_default_registry(enabled_modules={"market"}).list_tools()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            build_compatibility_manifest(
                package_version="0.2.0",
                runtime_profile="default",
                tools=[tools[0], copy.deepcopy(tools[0])],
            )

        non_finite = copy.deepcopy(tools[:1])
        non_finite[0]["inputSchema"]["properties"]["bad_default"] = {
            "type": "number",
            "default": float("nan"),
        }
        with self.assertRaises(ValueError):
            build_compatibility_manifest(
                package_version="0.2.0",
                runtime_profile="default",
                tools=non_finite,
            )

        manifest = build_compatibility_manifest(
            package_version="0.2.0",
            runtime_profile="default",
            tools=tools,
        )
        payload = dict(manifest)
        stored_digest = payload.pop("manifest_digest")
        self.assertEqual(stored_digest, _canonical_digest(payload))

        tampered = copy.deepcopy(manifest)
        tampered["tools"].append("market_tampered")
        tampered_payload = dict(tampered)
        tampered_stored = tampered_payload.pop("manifest_digest")
        self.assertNotEqual(tampered_stored, _canonical_digest(tampered_payload))

    def test_local_and_cloud_profiles_publish_actual_effective_contracts(self):
        from weex_mcp.cloud import build_cloud_app
        from weex_mcp.local import build_local_user_service
        from weex_mcp.secret_provider import UnconfiguredSecretProvider
        from weex_mcp.settings import Settings

        local_services = {
            False: build_local_user_service(
                settings=Settings(trade_enabled=False),
                secret_provider=UnconfiguredSecretProvider(),
            ),
            True: build_local_user_service(
                settings=Settings(trade_enabled=True),
                secret_provider=UnconfiguredSecretProvider(),
            ),
        }
        cloud_base = {
            "WEEX_SERVICE_AUTH_TOKEN": "T" * 48,
        }
        with patch("weex_mcp.cloud.build_asgi_app", side_effect=lambda *, service: service):
            cloud_services = {
                False: build_cloud_app(cloud_base),
                True: build_cloud_app(cloud_base | {"WEEX_TRADE_ENABLED": "true"}),
            }

        manifests = {}
        for trade_enabled, service in local_services.items():
            manifest = _discover(service)[1]
            manifests[("local_user", trade_enabled)] = manifest
            self.assertEqual(manifest["runtime_profile"], "local_user")
            self.assertEqual(manifest["trade_enabled"], trade_enabled)
            self.assertEqual(len(manifest["tools"]), 45 if trade_enabled else 31)
            self.assertEqual(
                manifest["modules"],
                ["account", "market", "partner", "trade"]
                if trade_enabled
                else ["account", "market", "partner"],
            )
            self.assertEqual(manifest["credential_modes"], [])
            self.assertFalse(manifest["delegated_authorization"])

        for trade_enabled, service in cloud_services.items():
            manifest = _discover(service)[1]
            manifests[("cloud_public", trade_enabled)] = manifest
            self.assertEqual(manifest["runtime_profile"], "default")
            self.assertFalse(manifest["trade_enabled"])
            self.assertEqual(len(manifest["tools"]), 13)
            self.assertEqual(manifest["modules"], ["market"])
            self.assertEqual(manifest["credential_modes"], [])
            self.assertFalse(manifest["delegated_authorization"])

        self.assertEqual(len({item["manifest_digest"] for item in manifests.values()}), 3)
        serialized = json.dumps(list(manifests.values()), sort_keys=True)
        for secret in ("T" * 48, "api-spot.weex.com", "credential-ref-value"):
            self.assertNotIn(secret, serialized)

    def test_default_profile_and_legacy_current_discovery_share_compatibility_metadata(self):
        from weex_mcp.service import build_default_service

        service = build_default_service()
        modern, modern_manifest = _discover(service)
        self.assertEqual(modern_manifest["runtime_profile"], "default")
        self.assertFalse(modern_manifest["trade_enabled"])
        self.assertEqual(len(modern_manifest["tools"]), 13)
        self.assertEqual(modern_manifest["credential_modes"], [])
        self.assertEqual(modern_manifest["modules"], ["market"])
        self.assertFalse(modern_manifest["delegated_authorization"])
        self.assertIn("resultType", modern["result"])

        for version in ("2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                legacy, legacy_manifest = _discover(service, protocol_version=version)
                self.assertEqual(legacy_manifest, modern_manifest)
                self.assertNotIn("resultType", legacy["result"])

    def test_runtime_profile_invariants_reject_mislabelled_effective_contracts(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings
        from weex_mcp.tool_registry import build_default_registry

        invalid = (
            {
                "runtime_profile": "local_user",
                "settings": Settings(trade_enabled=False),
                "registry": build_default_registry(),
            },
            {
                "runtime_profile": "broker_server",
                "settings": Settings(trade_enabled=False),
                "registry": build_default_registry(enabled_modules={"market"}),
            },
        )
        for kwargs in invalid:
            with self.subTest(runtime_profile=kwargs["runtime_profile"]):
                with self.assertRaisesRegex(ValueError, "runtime.profile|runtime profile"):
                    build_default_service(**kwargs)

    def test_broker_manifests_publish_only_the_two_oauth_tools(self):
        from weex_mcp.compatibility import build_boundary_static_manifest, build_compatibility_manifest

        tools = _broker_tools()
        names = sorted(tool["name"] for tool in tools)
        active = build_compatibility_manifest(
            package_version="0.3.99", runtime_profile="broker_server", tools=tools,
        )
        static = build_boundary_static_manifest(
            package_version="0.3.99", composition_kind="broker_server", tools=tools,
        )
        self.assertEqual(active["runtime_profile"], "broker_server")
        self.assertEqual(static["composition_kind"], "broker_server")
        self.assertEqual(active["tools"], names)
        self.assertEqual(static["tools"], names)
        self.assertEqual(active["modules"], ["broker"])
        self.assertEqual(active["credential_modes"], [])
        self.assertFalse(active["delegated_authorization"])
        self.assertFalse(active["trade_enabled"])
        self.assertEqual(static["versions"], {
            "package": "0.3.99",
            "tool_contract": "2",
            "manifest": "2",
            "broker_oauth": "2",
        })
        self.assertNotIn("boundary_contract_digest", static)
        self.assertNotIn("grant_consumer_version", static)
        for manifest in (active, static):
            self.assertEqual(manifest["package_version"], "0.3.99")
            content = dict(manifest)
            digest = content.pop("manifest_digest")
            self.assertEqual(digest, _canonical_digest(content))

    def test_manifests_reject_broker_tools_in_default_and_local_profiles(self):
        from weex_mcp.compatibility import build_boundary_static_manifest, build_compatibility_manifest

        for profile in ("default", "local_user"):
            with self.subTest(profile=profile):
                with self.assertRaises(ValueError):
                    build_compatibility_manifest(
                        package_version="0.3.99", runtime_profile=profile, tools=_broker_tools(),
                    )
                with self.assertRaises(ValueError):
                    build_boundary_static_manifest(
                        package_version="0.3.99", composition_kind=profile, tools=_broker_tools(),
                    )

    def test_broker_manifests_reject_other_tools_or_private_account_arguments(self):
        from weex_mcp.compatibility import build_boundary_static_manifest, build_compatibility_manifest

        tools = _broker_tools()
        wrong_module = _broker_tools()
        wrong_module[0]["_meta"]["com.weex/mcp"]["module"] = "market"
        extra_tool = _broker_tools()[0]
        extra_tool["name"] = "broker_oauth_other"
        open_schema = _broker_tools()
        open_schema[0]["inputSchema"]["additionalProperties"] = True
        optional_exchange = _broker_tools()
        optional_exchange[1]["inputSchema"]["required"] = []
        invalid = {
            "missing tool": tools[:1],
            "duplicate tool": [tools[0], tools[0]],
            "extra tool": [*tools, extra_tool],
            "non-Broker module": wrong_module,
            "open input schema": open_schema,
            "optional exchange parameters": optional_exchange,
        }
        for field in ("credential", "delegated_authorization", "flow_id"):
            with_argument = _broker_tools()
            with_argument[1]["inputSchema"]["properties"][field] = {"type": "string"}
            invalid[field] = with_argument

        for reason, catalog in invalid.items():
            with self.subTest(reason=reason):
                with self.assertRaises(ValueError):
                    build_compatibility_manifest(
                        package_version="0.3.99", runtime_profile="broker_server", tools=catalog,
                    )
                with self.assertRaises(ValueError):
                    build_boundary_static_manifest(
                        package_version="0.3.99", composition_kind="broker_server", tools=catalog,
                    )

    def test_unpublished_version_source_package_and_docs_contract(self):
        from weex_mcp import __version__

        server = json.loads((ROOT / "server.json").read_text())
        self.assertEqual(__version__, "0.1.0")
        self.assertEqual(server["version"], __version__)
        self.assertEqual(server["packages"][0]["version"], __version__)
        self.assertTrue((ROOT / "src" / "weex_mcp" / "compatibility.py").is_file())
        self.assertFalse((ROOT / "src" / "weex_mcp" / "compatibility.json").exists())
        package_init = (ROOT / "src" / "weex_mcp" / "__init__.py").read_text()
        self.assertNotIn("compatibility", package_init)

        readme = (ROOT / "README.md").read_text()
        deployment = (ROOT / "DEPLOYMENT.md").read_text()
        for required in (
            "13",
            "32 read tools",
            "46 with Trade enabled",
            "Local User",
            "Broker",
            "Partner",
            "compatibility",
            "schema_digest",
        ):
            with self.subTest(document="README", required=required):
                self.assertIn(required, readme)
        for required in (
            "0.1.0",
            "unpublished",
            "manifest_digest",
            "tool_set_digest",
            "schema_digest",
            "candidate artifact",
            "exact artifact",
            "rollback",
        ):
            with self.subTest(document="DEPLOYMENT", required=required):
                self.assertIn(required, deployment)


if __name__ == "__main__":
    unittest.main()
