from __future__ import annotations

import importlib
import importlib.util
import json
import unittest
from unittest.mock import patch


class RecordingTradeAdapter:
    def __init__(self, provider, events):
        self.provider = provider
        self.events = events
        self.execute_calls = 0
        self.resolve_calls = 0

    def resolve_credential(self, *, credential_argument, context):
        self.resolve_calls += 1
        return self.provider.resolve(
            credential_argument=credential_argument,
            context=context,
            required_permission="TRADE",
        )

    def preview_order(self, *, arguments, credential, credential_argument, context):
        self.events.append("preview")
        return {
            "risk_signature": "order-risk",
            "summary": {
                "action": "order",
                "market": arguments["market"],
                "trading_mode": arguments["trading_mode"],
                "endpoint": "/api/v3/order",
                "request_body": {
                    "symbol": arguments["symbol"],
                    "side": arguments["side"],
                    "type": arguments["order_type"],
                    "quantity": arguments["quantity"],
                    "newClientOrderId": arguments["client_order_id"],
                },
            },
            "risk": {"status": "review_required", "alerts": ["order"]},
        }

    def confirm_order(self, *, execution, credential, credential_argument, context):
        self.events.append("confirm")
        self.execute_calls += 1
        return {"success": True, "status": "accepted"}


class RecordingAuthorizer:
    def __init__(self, events, *, result="verified"):
        self.events = events
        self.result = result
        self.calls = []

    def authorize(self, **kwargs):
        self.events.append("authorize")
        self.calls.append(kwargs)
        if self.result != "verified":
            return self.result
        from weex_mcp.execution_authorization import VerifiedExecutionAuthorization

        return VerifiedExecutionAuthorization(
            authorization_id="authorization-1",
            scope_fingerprint="fp_scope",
            expires_at=1_900_000_000,
            audit_metadata={"strategy": "grid"},
        )


class DenyingAuthorizer:
    def __init__(self, events):
        self.events = events
        self.calls = 0

    def authorize(self, **_kwargs):
        from weex_mcp.execution_authorization import ExecutionAuthorizationError

        self.events.append("authorize")
        self.calls += 1
        raise ExecutionAuthorizationError(
            "execution_authorization_denied",
            "opaque-ref-must-not-escape",
        )


class ExecutionAuthorizationContractTests(unittest.TestCase):
    def _module(self):
        spec = importlib.util.find_spec("weex_mcp.execution_authorization")
        self.assertIsNotNone(spec, "weex_mcp.execution_authorization module is missing")
        return importlib.import_module("weex_mcp.execution_authorization")

    def test_default_authorizer_fails_closed_without_leaking_ref(self):
        from weex_mcp.tenant_context import TenantContext
        from weex_mcp.trade_execution import TradeExecution

        module = self._module()
        authorizer = module.FailClosedExecutionAuthorizer()
        with self.assertRaises(module.ExecutionAuthorizationError) as raised:
            authorizer.authorize(
                context=TenantContext(tenant_id="local", user_id="user", session_id="session"),
                credential_fingerprint="fp_credential",
                execution=TradeExecution(
                    action="order",
                    market="spot",
                    trading_mode="live",
                    summary={"action": "order"},
                    risk={"status": "review_required"},
                    risk_signature="risk-1",
                ),
                delegated_ref={"ref": "SECRET_AUTHORIZATION_REF"},
            )

        self.assertEqual(raised.exception.code, "execution_authorizer_unconfigured")
        self.assertNotIn("SECRET_AUTHORIZATION_REF", raised.exception.safe_message())

    def test_verified_authorization_exposes_only_redacted_audit_facts(self):
        module = self._module()
        verified = module.VerifiedExecutionAuthorization(
            authorization_id="authorization-1",
            scope_fingerprint="fp_scope",
            expires_at=1_900_000_000,
            audit_metadata={"strategy": "grid", "api_secret": "MUST_NOT_ESCAPE"},
        )

        audit = verified.safe_audit_dict()
        self.assertEqual(audit["authorization_id"], "authorization-1")
        self.assertEqual(audit["scope_fingerprint"], "fp_scope")
        self.assertEqual(audit["authorization_expires_at"], 1_900_000_000)
        serialized = json.dumps(audit, sort_keys=True)
        self.assertIn("grid", serialized)
        self.assertNotIn("MUST_NOT_ESCAPE", serialized)


class DelegatedExecutionTests(unittest.TestCase):
    def _arguments(self):
        return {
            "market": "spot",
            "trading_mode": "live",
            "symbol": "BTCUSDT",
            "side": "BUY",
            "order_type": "MARKET",
            "quantity": "0.001",
            "client_order_id": "delegated-order-1",
            "credential": {"type": "credential_ref", "key_id": "key", "ref": "profile"},
        }

    def _components(self):
        from weex_mcp.secret_provider import StaticMappingSecretProvider

        provider = StaticMappingSecretProvider(
            {
                "profile": {
                    "api_key": "AK",
                    "api_secret": "SK",
                    "api_passphrase": "PP",
                    "permissions": ["TRADE"],
                },
                "other-profile": {
                    "api_key": "AK_OTHER",
                    "api_secret": "SK_OTHER",
                    "api_passphrase": "PP_OTHER",
                    "permissions": ["TRADE"],
                }
            }
        )
        events = []
        return provider, events, RecordingTradeAdapter(provider, events)

    def _service(self, *, provider, adapter, authorizer=None):
        from weex_mcp.local import build_local_user_service
        from weex_mcp.settings import Settings

        kwargs = {
            "settings": Settings(trade_enabled=True, approval_token_secret="s" * 32),
            "secret_provider": provider,
            "trade_adapter": adapter,
        }
        if authorizer is not None:
            kwargs["execution_authorizer"] = authorizer
        try:
            return build_local_user_service(**kwargs)
        except TypeError as exc:
            self.fail(f"local execution authorizer injection is missing: {exc}")

    def _call(self, service, name, arguments):
        return service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": name,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )["result"]["structuredContent"]

    def test_delegated_authorizer_runs_after_recheck_and_before_confirm(self):
        provider, events, adapter = self._components()
        authorizer = RecordingAuthorizer(events)
        service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
        arguments = self._arguments()
        preview = self._call(service, "trade_preview_order", arguments)
        events.clear()

        confirmed = self._call(
            service,
            "trade_confirm_order",
            arguments
            | {
                "preview_id": preview["preview_id"],
                "delegated_authorization": {"ref": "opaque-authorization-ref"},
            },
        )

        self.assertTrue(confirmed["ok"])
        self.assertEqual(events, ["authorize", "preview", "confirm"])
        self.assertEqual(len(authorizer.calls), 1)
        call = authorizer.calls[0]
        self.assertEqual(call["delegated_ref"], {"ref": "opaque-authorization-ref"})
        self.assertEqual(call["execution"].summary["request_body"]["newClientOrderId"], "delegated-order-1")
        self.assertTrue(call["credential_fingerprint"].startswith("fp_"))
        self.assertEqual(confirmed["audit"]["authorization_id"], "authorization-1")

    def test_delegated_authorization_expiry_returns_not_sent_before_confirmation(self):
        from weex_mcp.execution_authorization import VerifiedExecutionAuthorization

        fixed_now = 1_800_000_000
        for expires_after, recheck_seconds, expected_events in (
            (-1, 0, ["authorize"]),
            (0, 0, ["authorize"]),
            (1, 1, ["authorize", "preview"]),
        ):
            with self.subTest(expires_after=expires_after, recheck_seconds=recheck_seconds):
                provider, events, adapter = self._components()
                now = [fixed_now]
                authorizer = RecordingAuthorizer(
                    events,
                    result=VerifiedExecutionAuthorization(
                        authorization_id="test-authorization", scope_fingerprint="scope",
                        expires_at=fixed_now + expires_after, audit_metadata={},
                    ),
                )
                service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
                service.approval_codec._time_func = lambda now=now: now[0]
                arguments = self._arguments()
                preview = self._call(service, "trade_preview_order", arguments)
                events.clear()
                original_preview = adapter.preview_order

                def recheck(now=now, recheck_seconds=recheck_seconds, original_preview=original_preview, **kwargs):
                    now[0] += recheck_seconds
                    return original_preview(**kwargs)

                with patch.object(adapter, "preview_order", side_effect=recheck):
                    result = self._call(
                        service, "trade_confirm_order",
                        arguments | {
                            "preview_id": preview["preview_id"],
                            "delegated_authorization": {"ref": "opaque-authorization-ref"},
                        },
                    )

                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], "execution_authorization_expired")
                self.assertEqual(result["outcome"]["class"], "not_sent")
                self.assertFalse(result["outcome"]["write_attempted"])
                self.assertEqual(events, expected_events)
                self.assertEqual(adapter.execute_calls, 0)
                self.assertEqual(len(authorizer.calls), 1)

    def test_builtin_transport_stays_unsent_if_delegation_expires_during_signing(self):
        from unittest.mock import Mock

        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.execution_authorization import VerifiedExecutionAuthorization

        provider, events, _ = self._components()
        now = [1_800_000_000]
        cutoff = now[0] + 1
        transport = Mock(return_value=b'{"orderId":42,"clientOrderId":"delegated-order-1"}')
        market = Mock()
        market.get_exchange_info.return_value = {"symbols": [{
            "symbol": "BTCUSDT", "status": "TRADING", "enableTrade": True, "stepSize": "0.001",
            "tickSize": "0.1", "minTradeAmount": "0.001",
        }]}

        def sign_at_expiry():
            now[0] = cutoff
            return cutoff

        adapter = WeexTradeRestAdapter(
            secret_provider=provider, market_adapter=market, transport=transport, time_func=sign_at_expiry,
        )
        authorizer = RecordingAuthorizer(events, result=VerifiedExecutionAuthorization(
            authorization_id="test-authorization", scope_fingerprint="scope", expires_at=cutoff, audit_metadata={},
        ))
        service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
        service.approval_codec._time_func = lambda: now[0]
        arguments = self._arguments()
        preview = self._call(service, "trade_preview_order", arguments)
        self.assertTrue(preview["ok"], preview.get("error"))
        confirmed = self._call(service, "trade_confirm_order", arguments | {
            "preview_id": preview["preview_id"], "delegated_authorization": {"ref": "opaque-authorization-ref"},
        })
        self.assertFalse(confirmed["ok"])
        self.assertEqual(confirmed["error"]["code"], "execution_authorization_expired")
        self.assertEqual(confirmed["outcome"]["class"], "not_sent")
        self.assertFalse(confirmed["outcome"]["write_attempted"])
        transport.assert_not_called()

    def test_preview_token_expiring_during_recheck_blocks_interactive_and_delegated_confirm(self):
        for confirmation in (
            {"confirmation": {"accepted": True}},
            {"delegated_authorization": {"ref": "opaque-authorization-ref"}},
        ):
            with self.subTest(confirmation=tuple(confirmation)):
                provider, events, adapter = self._components()
                authorizer = RecordingAuthorizer(events)
                service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
                now = [1_800_000_000]
                service.approval_codec._time_func = lambda now=now: now[0]
                arguments = self._arguments()
                preview = self._call(service, "trade_preview_order", arguments)
                cutoff = preview["expires_at"]
                original_preview = adapter.preview_order
                events.clear()

                def recheck(now=now, cutoff=cutoff, original_preview=original_preview, **kwargs):
                    now[0] = cutoff
                    return original_preview(**kwargs)

                with patch.object(adapter, "preview_order", side_effect=recheck):
                    confirmed = self._call(
                        service, "trade_confirm_order",
                        arguments | {"preview_id": preview["preview_id"]} | confirmation,
                    )

                self.assertFalse(confirmed["ok"])
                self.assertEqual(confirmed["error"]["code"], "approval_token_expired")
                self.assertEqual(confirmed["outcome"]["class"], "not_sent")
                self.assertFalse(confirmed["outcome"]["write_attempted"])
                self.assertEqual(adapter.execute_calls, 0)
                self.assertEqual(events[-1], "preview")

    def test_builtin_transport_stays_unsent_if_preview_token_expires_during_signing(self):
        from unittest.mock import Mock

        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        for confirmation in (
            {"confirmation": {"accepted": True}},
            {"delegated_authorization": {"ref": "opaque-authorization-ref"}},
        ):
            with self.subTest(confirmation=tuple(confirmation)):
                provider, events, _ = self._components()
                now = [1_800_000_000]
                cutoff = [None]
                transport = Mock(return_value=b'{"orderId":42,"clientOrderId":"delegated-order-1"}')
                market = Mock()
                market.get_exchange_info.return_value = {"symbols": [{
                    "symbol": "BTCUSDT", "status": "TRADING", "enableTrade": True, "stepSize": "0.001",
                    "tickSize": "0.1", "minTradeAmount": "0.001",
                }]}

                def sign_at_expiry(now=now, cutoff=cutoff):
                    now[0] = cutoff[0]
                    return now[0]

                adapter = WeexTradeRestAdapter(
                    secret_provider=provider, market_adapter=market, transport=transport, time_func=sign_at_expiry,
                )
                service = self._service(provider=provider, adapter=adapter, authorizer=RecordingAuthorizer(events))
                service.approval_codec._time_func = lambda now=now: now[0]
                arguments = self._arguments()
                preview = self._call(service, "trade_preview_order", arguments)
                cutoff[0] = preview["expires_at"]
                confirmed = self._call(
                    service, "trade_confirm_order",
                    arguments | {"preview_id": preview["preview_id"]} | confirmation,
                )
                self.assertFalse(confirmed["ok"])
                self.assertEqual(confirmed["error"]["code"], "approval_token_expired")
                self.assertEqual(confirmed["outcome"]["class"], "not_sent")
                self.assertFalse(confirmed["outcome"]["write_attempted"])
                transport.assert_not_called()

    def test_delegated_authorizer_annotations_do_not_modify_signed_nested_values(self):
        provider, events, adapter = self._components()

        class AnnotatingAuthorizer(RecordingAuthorizer):
            def authorize(self, **kwargs):
                kwargs["execution"].summary["request_body"]["audit_only"] = True
                kwargs["execution"].risk["alerts"].append("audit-only")
                return super().authorize(**kwargs)

        authorizer = AnnotatingAuthorizer(events)
        service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
        arguments = self._arguments()
        preview = self._call(service, "trade_preview_order", arguments)
        confirmed = self._call(service, "trade_confirm_order", arguments | {
            "preview_id": preview["preview_id"], "delegated_authorization": {"ref": "opaque-authorization-ref"},
        })

        self.assertTrue(confirmed["ok"], confirmed.get("error"))
        self.assertEqual(adapter.execute_calls, 1)
        self.assertEqual(len(authorizer.calls), 1)

    def test_delegated_close_all_accepts_an_acknowledged_signed_empty_body(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.secret_provider import StaticMappingSecretProvider

        calls = []
        provider = StaticMappingSecretProvider({
            "profile": {
                "api_key": "AK", "api_secret": "SK", "api_passphrase": "PP",
                "permissions": ["TRADE", "USER_DATA"],
            }
        })

        def transport(prepared, _timeout):
            calls.append((prepared["method"], prepared["body"]))
            if prepared["method"] == "GET":
                return b'[{"positionId":"7","symbol":"BTCUSDT","positionAmt":"0.001"}]'
            return b'[{"positionId":"7","success":true,"successOrderId":"8"}]'

        authorizer = RecordingAuthorizer([])
        service = self._service(
            provider=provider,
            adapter=WeexTradeRestAdapter(secret_provider=provider, transport=transport),
            authorizer=authorizer,
        )
        arguments = {
            "market": "futures", "trading_mode": "live", "scope": "all",
            "acknowledge_all_positions": True, "credential": self._arguments()["credential"],
        }
        preview = self._call(service, "trade_preview_close_positions", arguments)
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["summary"]["request_body"], {})
        result = self._call(
            service, "trade_confirm_close_positions",
            arguments | {
                "preview_id": preview["preview_id"],
                "delegated_authorization": {"ref": "opaque-authorization-ref"},
            },
        )
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["outcome"]["class"], "accepted")
        self.assertEqual(len(authorizer.calls), 1)
        self.assertEqual(authorizer.calls[0]["execution"].summary["request_body"], {})
        self.assertEqual(calls, [("GET", {}), ("GET", {}), ("POST", {})])

    def test_preview_rejects_explicit_empty_permissions_before_resolving_credential(self):
        provider, events, adapter = self._components()
        service = self._service(provider=provider, adapter=adapter)
        arguments = self._arguments()
        arguments["credential"]["permissions"] = []

        result = self._call(service, "trade_preview_order", arguments)

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(adapter.resolve_calls, 0)
        self.assertEqual(events, [])

    def test_declared_trade_only_permission_blocks_private_read_and_delegated_callback(self):
        from unittest.mock import Mock
        from urllib.parse import urlsplit

        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.secret_provider import StaticMappingSecretProvider

        provider = StaticMappingSecretProvider({"profile": {
            "api_key": "AK", "api_secret": "SK", "api_passphrase": "PP",
            "permissions": ["TRADE", "USER_DATA"],
        }})
        market = Mock()
        market.get_exchange_info.return_value = {
            "symbols": [{"symbol": "BTCUSDT", "minLeverage": 1, "maxLeverage": 100}],
        }

        def reply(prepared, _timeout):
            path = urlsplit(prepared["url"]).path
            if prepared["method"] == "GET" and path.endswith("/symbolConfig"):
                return b'[{"symbol":"BTCUSDT","marginType":"CROSSED","separatedType":"COMBINED","crossLeverage":"5","isolatedLongLeverage":"3","isolatedShortLeverage":"3"}]'
            if prepared["method"] == "GET" and path.endswith("/allPosition"):
                return b'[{"positionId":"7","symbol":"BTCUSDT","positionAmt":"0.001","marginType":"ISOLATED","isolatedMargin":"10"}]'
            raise AssertionError("TRADE-only confirmation must never dispatch a write")

        transport = Mock(side_effect=reply)
        adapter = WeexTradeRestAdapter(secret_provider=provider, market_adapter=market, transport=transport)
        authorizer = RecordingAuthorizer([])
        service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
        base = {"market": "futures", "trading_mode": "live", "credential": self._arguments()["credential"]}
        for action, fields in (
            ("leverage", {"symbol": "BTCUSDT", "margin_mode": "cross", "leverage": "7"}),
            ("close_positions", {"scope": "position", "position_id": "7"}),
            ("position_margin", {"isolated_position_id": "7", "adjustment": "increase", "amount": "1"}),
            ("auto_append_margin", {"position_id": "7", "enabled": True}),
            ("margin_mode", {"symbol": "BTCUSDT", "margin_mode": "isolated", "separated_type": "SEPARATED"}),
        ):
            arguments = base | fields
            preview_tool = f"trade_preview_{action}"
            with self.subTest(action=action, phase="preview"):
                transport.reset_mock()
                limited = arguments | {"credential": base["credential"] | {"permissions": ["TRADE"]}}
                preview = self._call(service, preview_tool, limited)
                self.assertEqual(preview.get("error", {}).get("code"), "permission_denied")
                self.assertNotIn("preview_id", preview)
                transport.assert_not_called()
            for approval in (
                {"confirmation": {"accepted": True}},
                {"delegated_authorization": {"ref": "opaque-authorization-ref"}},
            ):
                with self.subTest(action=action, phase=tuple(approval)):
                    preview = self._call(service, preview_tool, arguments)
                    self.assertTrue(preview["ok"], preview.get("error"))
                    transport.reset_mock()
                    authorizer.calls.clear()
                    result = self._call(service, f"trade_confirm_{action}", limited | approval | {
                        "preview_id": preview["preview_id"],
                    })
                    self.assertEqual(result.get("error", {}).get("code"), "permission_denied")
                    self.assertEqual(result["outcome"]["class"], "not_sent")
                    self.assertEqual(authorizer.calls, [])
                    transport.assert_not_called()

    def test_missing_or_invalid_authorizer_fails_before_confirm_transport(self):
        arguments = self._arguments()
        for authorizer, expected_code in (
            (None, "execution_authorizer_unconfigured"),
            (DenyingAuthorizer([]), "execution_authorization_denied"),
            (RecordingAuthorizer([], result=object()), "execution_authorization_invalid"),
        ):
            with self.subTest(expected_code=expected_code):
                provider, events, adapter = self._components()
                if isinstance(authorizer, RecordingAuthorizer):
                    authorizer.events = events
                if isinstance(authorizer, DenyingAuthorizer):
                    authorizer.events = events
                service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
                preview = self._call(service, "trade_preview_order", arguments)
                events.clear()
                result = self._call(
                    service,
                    "trade_confirm_order",
                    arguments
                    | {
                        "preview_id": preview["preview_id"],
                        "delegated_authorization": {"ref": "opaque-authorization-ref"},
                    },
                )

                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], expected_code)
                self.assertEqual(adapter.execute_calls, 0)
                self.assertFalse(any(event in {"preview", "access", "confirm"} for event in events))
                self.assertEqual(adapter.resolve_calls, 2)

    def test_binding_mismatch_does_not_call_authorizer_or_confirm_transport(self):
        provider, events, adapter = self._components()
        authorizer = RecordingAuthorizer(events)
        service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
        arguments = self._arguments()
        preview = self._call(service, "trade_preview_order", arguments)
        events.clear()

        result = self._call(
            service,
            "trade_confirm_order",
            arguments
            | {
                "quantity": "0.002",
                "preview_id": preview["preview_id"],
                "delegated_authorization": {"ref": "opaque-authorization-ref"},
            },
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "approval_mismatch")
        self.assertEqual(len(authorizer.calls), 1)
        self.assertEqual(events, ["authorize", "preview"])
        self.assertEqual(adapter.execute_calls, 0)

    def test_action_or_credential_mismatch_fails_before_authorizer_and_network_recheck(self):
        provider, events, adapter = self._components()
        authorizer = RecordingAuthorizer(events)
        service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
        arguments = self._arguments()
        preview = self._call(service, "trade_preview_order", arguments)

        cases = (
            (
                "action",
                "trade_confirm_cancel_order",
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "order_id": "123",
                    "credential": arguments["credential"],
                },
            ),
            (
                "credential",
                "trade_confirm_order",
                arguments
                | {
                    "credential": {
                        "type": "credential_ref",
                        "key_id": "other-key",
                        "ref": "other-profile",
                    }
                },
            ),
        )
        for label, tool_name, current_arguments in cases:
            with self.subTest(label=label):
                events.clear()
                authorizer.calls.clear()
                before_resolve = adapter.resolve_calls
                result = self._call(
                    service,
                    tool_name,
                    current_arguments
                    | {
                        "preview_id": preview["preview_id"],
                        "delegated_authorization": {"ref": "opaque-authorization-ref"},
                    },
                )

                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], "approval_mismatch")
                self.assertEqual(authorizer.calls, [])
                self.assertEqual(events, [])
                self.assertEqual(adapter.resolve_calls, before_resolve + 1)
                self.assertEqual(adapter.execute_calls, 0)

    def test_malformed_signed_execution_claims_fail_before_authorizer_and_network_recheck(self):
        from weex_mcp.tenant_context import TenantContext

        provider, events, adapter = self._components()
        authorizer = RecordingAuthorizer(events)
        service = self._service(provider=provider, adapter=adapter, authorizer=authorizer)
        arguments = self._arguments()
        resolved = provider.resolve(
            credential_argument=arguments["credential"],
            context=TenantContext(tenant_id="mcp", user_id="anonymous", session_id="request"),
            required_permission="TRADE",
        )
        malformed_token = service.approval_codec.issue(
            action="order",
            credential_fingerprint=resolved.fingerprint,
            summary={"action": "order", "market": ["spot"], "trading_mode": "live"},
            risk={"status": "review_required"},
            risk_signature="risk-1",
        )

        result = self._call(
            service,
            "trade_confirm_order",
            arguments
            | {
                "preview_id": malformed_token,
                "delegated_authorization": {"ref": "opaque-authorization-ref"},
            },
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "approval_token_invalid")
        self.assertEqual(authorizer.calls, [])
        self.assertEqual(events, [])
        self.assertEqual(adapter.execute_calls, 0)

    def test_runtime_rejects_interactive_and_delegated_authorization_together(self):
        from weex_mcp.approval_token import ApprovalTokenCodec
        from weex_mcp.execution_authorization import FailClosedExecutionAuthorizer
        from weex_mcp.tenant_context import TenantContext
        from weex_mcp.tools.trade import confirm_order

        provider, events, adapter = self._components()
        arguments = self._arguments() | {
            "preview_id": "not-used",
            "confirmation": {"accepted": True},
            "delegated_authorization": {"ref": "opaque-authorization-ref"},
        }
        try:
            result = confirm_order(
                arguments,
                context=TenantContext(tenant_id="local", user_id="user", session_id="session"),
                trade_enabled=True,
                approval_codec=ApprovalTokenCodec(secret="s" * 32),
                adapter=adapter,
                execution_authorizer=FailClosedExecutionAuthorizer(),
            )
        except TypeError as exc:
            self.fail(f"trade runtime authorizer defense is missing: {exc}")

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "invalid_arguments")
        self.assertEqual(events, [])
        self.assertEqual(adapter.execute_calls, 0)


if __name__ == "__main__":
    unittest.main()
