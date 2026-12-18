from __future__ import annotations

import json
import time
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from tests.context_helpers import authenticated_context

from weex_mcp.adapters.rest_errors import WeexHttpResponse
from weex_mcp.broker import build_broker_oauth_service, build_broker_service
from weex_mcp.execution_authorization import ExecutionGrant, GrantClaim, GrantConsumerError, IssuedGrant
from weex_mcp.local import build_embedded_service, describe_request
from weex_mcp.secret_provider import ResolvedWeexCredential, UnconfiguredSecretProvider
from weex_mcp.service import McpService, build_default_service
from weex_mcp.settings import Settings
from weex_mcp.standalone import build_standalone_service
from weex_mcp.tool_registry import ToolRegistry
from weex_mcp.tools.wallet import wallet_transfer_self_tool
from weex_mcp.trade_execution import PreparedMutationError

_FUNDING = "account_get_funding_balances"
_WALLET = "wallet_transfer_self"
_WALLET_ARGS = {
    "from_account_type": "SPOT", "to_account_type": "FUNDING", "coin": "USDT",
    "amount": "0.00000001", "biz_id": "wallet-test-001",
}
_BROKER = {
    "broker_management_register_user",
    "broker_management_get_user_status",
    "broker_management_update_user_status",
    "broker_management_transfer",
    "broker_management_get_transfer_history",
    "broker_management_create_api_key",
    "broker_management_update_api_key_permissions",
    "broker_management_delete_api_key",
}
_NEW = {_FUNDING, _WALLET, *_BROKER}
_STANDALONE_ENV = {
    "WEEX_MCP_STANDALONE_API_KEY": "example-key",
    "WEEX_MCP_STANDALONE_API_SECRET": "example-secret",
    "WEEX_MCP_STANDALONE_API_PASSPHRASE": "example-passphrase",
}


def _tools(service: McpService) -> set[str]:
    result = service.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]
    return {entry["name"] for entry in result["tools"]}


def _call(service, name, arguments, context=None):
    return service.handle_jsonrpc({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }, context=context)["result"]["structuredContent"]


def _provider():
    provider = Mock()
    provider.resolve.return_value = ResolvedWeexCredential(
        key_id="fixture-host-key", api_key="fixture-signing-key", api_secret="fixture-signing-secret",
        api_passphrase="fixture-signing-passphrase", permissions=frozenset(),
        fingerprint="fp_credential", valid_until=4_000_000_000_000,
    )
    return provider


def _issue_wallet_grant(service, consumer, context, *, arguments=None, now_ms=None, grant_expires_at=None):
    prepared = service.prepare_mutation(tool_name=_WALLET, arguments=arguments or _WALLET_ARGS,
                                        invocation_context=context, now_ms=now_ms)
    grant = ExecutionGrant(
        "wallet-grant", "ISSUED", context.principal.principal_id, context.account_binding.account_binding_id,
        context.credential_binding.credential_fingerprint, _WALLET, prepared.prepared_artifact_digest,
        prepared.execution_binding_digest, prepared.precondition.observed_at, grant_expires_at or prepared.expires_at,
    )
    consumer.load.return_value = IssuedGrant(grant, prepared, grant.issued_at)
    consumer.claim.side_effect = lambda **kwargs: GrantClaim(grant.grant_id, "claim", "CLAIMED", kwargs["now"])
    consumer.finalize.return_value = None
    return prepared, replace(context, execution_grant=grant)


class FundingWalletBrokerRuntimeTests(unittest.TestCase):
    def test_bound_direct_modes_add_funding_and_keep_write_tools_off_by_default(self) -> None:
        settings = Settings()
        standalone, _ = build_standalone_service(
            settings=settings, environ=_STANDALONE_ENV, local_process=True,
        )
        broker = build_broker_service(settings=settings, secret_provider=UnconfiguredSecretProvider())
        self.assertEqual(_tools(standalone) & _NEW, {_FUNDING})
        self.assertEqual(_tools(broker) & _NEW, {_FUNDING})

    def test_write_flags_only_enable_their_bound_runtime_tools(self) -> None:
        settings = Settings.from_environment({
            "WEEX_WALLET_ENABLED": "true",
            "WEEX_BROKER_MANAGEMENT_ENABLED": "true",
        })
        provider = UnconfiguredSecretProvider()
        standalone, _ = build_standalone_service(
            settings=settings, environ=_STANDALONE_ENV, local_process=True,
        )
        broker = build_broker_service(settings=settings, secret_provider=provider)
        self.assertEqual(_tools(standalone) & _NEW, {_FUNDING, _WALLET})
        self.assertEqual(_tools(broker) & _NEW, {_FUNDING, _WALLET, *_BROKER})
        for service in (standalone, broker):
            discovery = service.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "server/discover"})["result"]
            availability = discovery["_meta"]["com.weex/mcp"]["runtimeAvailability"]
            self.assertTrue(availability["mutation_ready"])

        public_standalone, _ = build_standalone_service(
            settings=settings, environ={}, local_process=True,
        )
        for service in (
            public_standalone,
            build_broker_service(settings=settings),
            build_broker_oauth_service(settings=settings),
            build_default_service(settings=settings),
        ):
            with self.subTest(profile=service.runtime_profile):
                self.assertFalse(_tools(service) & _NEW)

    def test_embedded_funding_and_opt_in_wallet_discover_and_describe_the_same_catalog(self) -> None:
        for trade in (False, True):
            for wallet in (False, True):
                with self.subTest(trade=trade, wallet=wallet):
                    settings = Settings(trade_enabled=trade, wallet_enabled=wallet)
                    service = build_embedded_service(settings=settings, secret_provider=UnconfiguredSecretProvider())
                    self.assertEqual(_tools(service) & _NEW, {_FUNDING, _WALLET} if wallet else {_FUNDING})
                    discovery = service.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "server/discover"})["result"]
                    availability = discovery["_meta"]["com.weex/mcp"]["runtimeAvailability"]
                    self.assertFalse(availability["mutation_ready"])
                    self.assertEqual("configure_execution_grant_consumer" in availability["action_required"], trade or wallet)
                    funding = describe_request(settings=settings, name=_FUNDING, arguments={"coin": "USDT"},
                                               runtime_profile="embedded")
                    self.assertTrue(funding["url"].endswith("/api/v3/account/funding-assets?coin=USDT"))
                    self.assertEqual(funding["_meta"]["com.weex/mcp"]["compatibility"], service.compatibility_manifest)
                    if wallet:
                        description = describe_request(settings=settings, name=_WALLET, arguments=_WALLET_ARGS,
                                                       runtime_profile="embedded")
                        self.assertTrue(description["url"].endswith("/api/v3/wallet/transfer/self"))
                        self.assertEqual(description["body"], {
                            "fromAccountType": "SPOT", "toAccountType": "FUNDING", "coin": "USDT",
                            "amount": "0.00000001", "bizId": "wallet-test-001",
                        })
                        self.assertEqual(description["_meta"]["com.weex/mcp"]["compatibility"], service.compatibility_manifest)

    def test_embedded_funding_requires_spot_read_capability_and_account_permission(self) -> None:
        provider = _provider()
        with patch("weex_mcp.adapters.account._default_transport", return_value=b'{"code":0,"data":[]}') as transport:
            service = build_embedded_service(settings=Settings(), secret_provider=provider)
            for context in (
                authenticated_context(host_policy_capabilities=frozenset()),
                authenticated_context(host_policy_capabilities=frozenset({"account.spot.get_funding_balances"}),
                                      upstream_permission_evidence={"accountDetails": "denied"}),
            ):
                self.assertEqual(_call(service, _FUNDING, {}, context)["error"]["code"], "permission_denied")
            provider.resolve.assert_not_called()
            context = authenticated_context(host_policy_capabilities=frozenset({"account.spot.get_funding_balances"}))
            self.assertTrue(_call(service, _FUNDING, {}, context)["ok"])
            transport.assert_called_once()

    def test_embedded_wallet_grant_binds_exact_args_and_allows_at_most_one_post(self) -> None:
        context = authenticated_context(host_policy_capabilities=frozenset({"wallet.spot.transfer_self"}),
                                        upstream_permission_evidence={"transfer": "verified"})
        consumer = Mock()
        response = b'{"code":0,"data":{"bizId":"openapi_wallet-test-001","result":true}}'
        with patch("weex_mcp.adapters.wallet._default_transport", return_value=response) as transport:
            service = build_embedded_service(settings=Settings(wallet_enabled=True), secret_provider=_provider(),
                                             grant_consumer=consumer)
            prepared, bound = _issue_wallet_grant(service, consumer, context)
            self.assertEqual((prepared.action, prepared.market, prepared.canonical_arguments),
                             ("transfer_self", "spot", _WALLET_ARGS))
            denied = _call(service, _WALLET, _WALLET_ARGS, context)
            self.assertFalse(denied["outcome"]["write_attempted"])
            wrong_amount = _call(service, _WALLET, {**_WALLET_ARGS, "amount": "1"}, bound)
            self.assertFalse(wrong_amount["outcome"]["write_attempted"])
            wrong_account = replace(bound, account_binding=replace(bound.account_binding, account_binding_id="other-account"))
            rejected = _call(service, _WALLET, _WALLET_ARGS, wrong_account)
            self.assertFalse(rejected["outcome"]["write_attempted"])
            consumer.claim.assert_not_called()
            transport.assert_not_called()
            result = _call(service, _WALLET, _WALLET_ARGS, bound)
            self.assertEqual(result["outcome"]["class"], "accepted")
            self.assertEqual(result["data"]["bizId"], "openapi_wallet-test-001")
            self.assertEqual(consumer.finalize.call_args.kwargs["terminal_state"], "ACCEPTED")
            consumer.claim.side_effect = GrantConsumerError("grant_unavailable", "Grant already used.")
            replay = _call(service, _WALLET, _WALLET_ARGS, bound)
            self.assertFalse(replay["outcome"]["write_attempted"])
            transport.assert_called_once()
            review = service.reconcile_mutation(prepared_mutation=prepared.to_dict(), invocation_context=context)
            self.assertEqual(review.status, "MANUAL_REVIEW_REQUIRED")
            self.assertEqual(review.evidence["identity"]["biz_id"], "wallet-test-001")
            transport.assert_called_once()

    def test_embedded_wallet_prepare_rejects_invalid_transfers_before_credential_resolution(self) -> None:
        provider = _provider()
        context = authenticated_context(host_policy_capabilities=frozenset({"wallet.spot.transfer_self"}),
                                        upstream_permission_evidence={"transfer": "verified"})
        service = build_embedded_service(settings=Settings(wallet_enabled=True), secret_provider=provider)
        for fields in ({"to_account_type": "SPOT"}, {"receive_uid": "2"}, {"amount": "0"}):
            with self.subTest(fields=fields), self.assertRaises(PreparedMutationError):
                service.prepare_mutation(tool_name=_WALLET, arguments={**_WALLET_ARGS, **fields}, invocation_context=context)
        provider.resolve.assert_not_called()

    def test_embedded_wallet_prepare_reports_missing_fields_before_resolving_credentials(self) -> None:
        provider = _provider()
        context = authenticated_context(host_policy_capabilities=frozenset({"wallet.spot.transfer_self"}),
                                        upstream_permission_evidence={"transfer": "verified"})
        service = build_embedded_service(settings=Settings(wallet_enabled=True), secret_provider=provider)
        cases = (
            (("from_account_type",), "Missing required field: from_account_type"),
            (("to_account_type",), "Missing required field: to_account_type"),
            (("coin",), "Missing required field: coin"),
            (("amount",), "Missing required field: amount"),
            (("from_account_type", "amount"), "Missing required fields: from_account_type, amount"),
        )
        for fields, message in cases:
            with self.subTest(fields=fields):
                arguments = {key: value for key, value in _WALLET_ARGS.items() if key not in fields}
                with self.assertRaises(PreparedMutationError) as failure:
                    service.prepare_mutation(tool_name=_WALLET, arguments=arguments, invocation_context=context)
                self.assertEqual(str(failure.exception), message)
        provider.resolve.assert_not_called()

    def test_embedded_wallet_prepare_requires_a_spot_wallet_binding_and_transfer_permission(self) -> None:
        from weex_mcp.secret_provider import SecretProviderError

        provider = _provider()
        service = build_embedded_service(settings=Settings(wallet_enabled=True), secret_provider=provider)
        policy = frozenset({"wallet.spot.transfer_self"})
        for context in (
            authenticated_context(host_policy_capabilities=policy, allowed_markets=frozenset({"futures"}),
                                  upstream_permission_evidence={"transfer": "verified"}),
            authenticated_context(host_policy_capabilities=policy, upstream_permission_evidence={"transfer": "denied"}),
            authenticated_context(host_policy_capabilities=frozenset(), upstream_permission_evidence={"transfer": "verified"}),
        ):
            with self.subTest(binding=context.credential_binding), self.assertRaises(SecretProviderError) as failure:
                service.prepare_mutation(tool_name=_WALLET, arguments=_WALLET_ARGS, invocation_context=context)
            self.assertEqual(failure.exception.code, "permission_denied")
        provider.resolve.assert_not_called()

    def test_embedded_wallet_pending_or_unknown_requires_review_without_retry(self) -> None:
        context = authenticated_context(host_policy_capabilities=frozenset({"wallet.spot.transfer_self"}),
                                        upstream_permission_evidence={"transfer": "unverified"})
        for effects, error_code in (({"return_value": b'{"code":-2443}'}, "wallet_transfer_pending"),
                                    ({"side_effect": TimeoutError}, "write_outcome_unknown")):
            with self.subTest(error=error_code), patch("weex_mcp.adapters.wallet._default_transport", **effects) as transport:
                consumer = Mock()
                service = build_embedded_service(settings=Settings(wallet_enabled=True), secret_provider=_provider(),
                                                 grant_consumer=consumer)
                _, bound = _issue_wallet_grant(service, consumer, context)
                result = _call(service, _WALLET, _WALLET_ARGS, bound)
                self.assertEqual(result["outcome"], {"class": "unknown", "write_attempted": True,
                                                    "grant_disposition": "review_required"})
                self.assertEqual(result["error"]["code"], error_code)
                self.assertEqual(consumer.finalize.call_args.kwargs["terminal_state"], "REVIEW_REQUIRED")
                transport.assert_called_once()

    def test_embedded_wallet_does_not_dispatch_after_its_confirmed_preview_expires(self) -> None:
        context = authenticated_context(host_policy_capabilities=frozenset({"wallet.spot.transfer_self"}),
                                        upstream_permission_evidence={"transfer": "verified"})
        consumer = Mock()
        now_ms = int(time.time() * 1000)
        with patch("weex_mcp.adapters.wallet._default_transport") as transport:
            service = build_embedded_service(settings=Settings(wallet_enabled=True), secret_provider=_provider(),
                                             grant_consumer=consumer)
            _, bound = _issue_wallet_grant(service, consumer, context, now_ms=now_ms - 301_000,
                                           grant_expires_at=now_ms + 60_000)
            result = _call(service, _WALLET, _WALLET_ARGS, bound)
            self.assertEqual(result["outcome"]["class"], "not_sent")
            self.assertEqual(consumer.finalize.call_args.kwargs["terminal_state"], "NOT_SENT_TERMINAL")
            transport.assert_not_called()

    def test_embedded_wallet_preserves_returned_business_id_when_grant_settlement_is_unknown(self) -> None:
        context = authenticated_context(host_policy_capabilities=frozenset({"wallet.spot.transfer_self"}),
                                        upstream_permission_evidence={"transfer": "verified"})
        consumer = Mock()
        receipt = b'{"code":0,"data":{"bizId":"openapi_generated","result":true}}'
        arguments = {key: value for key, value in _WALLET_ARGS.items() if key != "biz_id"}
        with patch("weex_mcp.adapters.wallet._default_transport", return_value=receipt) as transport:
            service = build_embedded_service(settings=Settings(wallet_enabled=True), secret_provider=_provider(),
                                             grant_consumer=consumer)
            _, bound = _issue_wallet_grant(service, consumer, context, arguments=arguments)
            consumer.finalize.side_effect = RuntimeError("settlement unavailable")
            result = _call(service, _WALLET, arguments, bound)
            self.assertEqual(result["outcome"]["class"], "unknown")
            self.assertEqual(result["error"]["details"]["biz_id"], "openapi_generated")
            transport.assert_called_once()

    def test_broker_wallet_sends_with_verified_host_bound_account_only(self) -> None:
        provider = _provider()
        response = b'{"code":0,"data":{"bizId":"openapi_wallet-test-001","result":true}}'
        with patch("weex_mcp.adapters.wallet._default_transport", return_value=response) as transport:
            service = build_broker_service(settings=Settings(wallet_enabled=True), secret_provider=provider)
            self.assertEqual(_call(service, _WALLET, _WALLET_ARGS)["error"]["code"], "unauthorized")
            no_policy = authenticated_context(host_policy_capabilities=frozenset())
            self.assertEqual(_call(service, _WALLET, _WALLET_ARGS, no_policy)["error"]["code"], "permission_denied")
            provider.resolve.assert_not_called()
            transport.assert_not_called()
            policy = frozenset({"wallet.spot.transfer_self"})
            first = authenticated_context(tenant_id="tenant-a", host_policy_capabilities=policy)
            second = authenticated_context(tenant_id="tenant-b", credential_fingerprint="other-fingerprint",
                                           host_policy_capabilities=policy)
            provider.resolve.side_effect = lambda invocation_context, required_capabilities: replace(
                provider.resolve.return_value, api_key=invocation_context.principal.tenant_id,
                fingerprint=invocation_context.credential_binding.credential_fingerprint,
            )
            for context in (first, second):
                self.assertTrue(_call(service, _WALLET, _WALLET_ARGS, context)["ok"])
            requests = [entry.args[0] for entry in transport.call_args_list]
            self.assertEqual([req["headers"]["ACCESS-KEY"] for req in requests], ["tenant-a", "tenant-b"])
            self.assertTrue(all(req["url"].endswith("/api/v3/wallet/transfer/self") for req in requests))
            self.assertTrue(all("receiveUid" not in json.loads(req["data"]) for req in requests))

    def test_manual_registry_does_not_bypass_wallet_opt_in_or_profile(self) -> None:
        standalone, _ = build_standalone_service(
            settings=Settings(), environ=_STANDALONE_ENV, local_process=True,
        )
        definitions = [standalone.registry.get_tool(name) for name in _tools(standalone)]
        registry = ToolRegistry([*(tool for tool in definitions if tool is not None), wallet_transfer_self_tool()])
        for profile, enabled in (("standalone", False), ("default", True), ("local_user", True)):
            with self.subTest(profile=profile, enabled=enabled), self.assertRaisesRegex(ValueError, "Wallet"):
                build_default_service(
                    settings=Settings(wallet_enabled=enabled), runtime_profile=profile, registry=registry,
                    secret_provider=UnconfiguredSecretProvider(),
                )

    def test_bound_broker_key_is_delivered_only_in_structured_content(self) -> None:
        context = authenticated_context()
        provider = Mock()
        provider.resolve.return_value = ResolvedWeexCredential(
            key_id="fixture-host-key", api_key="fixture-signing-key", api_secret="fixture-signing-secret",
            api_passphrase="fixture-signing-passphrase", permissions=frozenset(),
            fingerprint="fp_credential", valid_until=4_000_000_000_000,
        )
        key, secret, passphrase = "fixture-return-key", "fixture-return-secret", "fixture-input-passphrase"
        response = {"subUserId": 101, "apiKey": key, "secret": secret}
        transport = Mock(return_value=WeexHttpResponse(200, json.dumps(response).encode()))
        with patch("weex_mcp.adapters.broker_management._default_transport", transport):
            service = build_broker_service(settings=Settings(broker_management_enabled=True), secret_provider=provider)
            request = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "broker_management_create_api_key",
                    "arguments": {"sub_user_id": "101", "passphrase": passphrase},
                },
            }
            anonymous = service.handle_jsonrpc(request)["result"]
            self.assertEqual(anonymous["error"]["code"], "unauthorized")
            provider.resolve.assert_not_called()
            transport.assert_not_called()
            wrong_binding = authenticated_context(credential_fingerprint="fp_wrong")
            refused = service.handle_jsonrpc(request, context=wrong_binding)["result"]
            self.assertFalse(refused["ok"])
            transport.assert_not_called()

            with self.assertLogs("weex_mcp.audit", level="INFO") as event:
                accepted = service.handle_jsonrpc(request, context=context)["result"]

        transport.assert_called_once()
        private = accepted["structuredContent"]["data"]
        self.assertEqual((private["apiKey"], private["secret"], private["passphrase"]), (key, secret, passphrase))
        ordinary = json.dumps({k: v for k, v in accepted.items() if k != "structuredContent"})
        for value in (key, secret, passphrase, "fixture-signing-secret"):
            self.assertNotIn(value, ordinary)
            self.assertNotIn(value, "\n".join(event.output))
