"""Unit tests for Ring 1/2/3 simulation, Gemini fallback, and report formatting."""

from __future__ import annotations

import json
from typing import Any

from stis.llm.gemini_client import GeminiClient
from stis.simulate.business_impact import run_business_impact
from stis.simulate.code_impact import run_code_impact
from stis.simulate.human_impact import run_human_impact
from stis.simulate.report import (
    SimulationReport,
    build_report,
    format_report_markdown,
)


class _StubGraphClient:
    """Mock Neo4jClient returning fixture records keyed by Cypher query content."""

    def __init__(self, include_business_processes: bool = True) -> None:
        self.include_business_processes = include_business_processes

    def run_query(
        self,
        query: str,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if "CALLS|IMPORTS|CO_CHANGED_WITH" in query:
            return [
                {
                    "start_file": "payments/processor.py",
                    "affected_files": [
                        "payments/processor.py",
                        "payments/refund.py",
                        "api/routes.py",
                        "tests/test_payments.py",
                    ],
                    "affected_functions": ["authorize", "capture", "charge", "process_refund"],
                }
            ]
        if "EXPERTISE_IN" in query and "authorship_count" in query:
            return [
                {
                    "github_handle": "alice-chen",
                    "email": "alice@acme.dev",
                    "team": "payments-core",
                    "availability_status": "available",
                    "expertise_score": 92.5,
                    "authorship_count": 18,
                    "review_count": 9,
                    "incident_count": 2,
                    "is_on_owning_team": True,
                },
                {
                    "github_handle": "marcus-reed",
                    "email": "marcus@acme.dev",
                    "team": "payments-core",
                    "availability_status": "available",
                    "expertise_score": 64.0,
                    "authorship_count": 10,
                    "review_count": 7,
                    "incident_count": 0,
                    "is_on_owning_team": True,
                },
            ]
        if "open_p1_count" in query:
            return [
                {
                    "team_name": "payments-core",
                    "open_p1_count": 2,
                    "on_call": "alice-chen",
                    "member_count": 4,
                }
            ]
        if "BusinessProcess" in query:
            if self.include_business_processes:
                return [
                    {
                        "name": "Customer Checkout",
                        "criticality": "HIGH",
                        "description": "Processes card authorizations",
                        "owner_team": "payments-core",
                        "linked_files": ["payments/processor.py", "api/routes.py"],
                    }
                ]
            return []
        if "MATCH (i:Issue)" in query:
            return [
                {
                    "id": "iss-1",
                    "number": 101,
                    "title": "Checkout authorization timeout",
                    "priority": "P1",
                    "state": "open",
                    "labels": ["P1", "checkout"],
                    "file_path": "payments/processor.py",
                }
            ]
        if "MATCH (pr:PR)" in query:
            return [
                {
                    "number": 42,
                    "title": "Harden gateway retries",
                    "body": "Adds backoff",
                    "state": "merged",
                    "author": "alice-chen",
                    "file_path": "payments/processor.py",
                }
            ]
        return []


class _FakeGeminiClient:
    """Mock GeminiClient returning deterministic structured JSON."""

    def generate_simulation_report(
        self,
        code_impact: Any,
        human_impact: Any,
        business_impact: Any,
        user_question: str,
        unstructured_context: list[dict[str, Any]] | None = None,
    ) -> str:
        return json.dumps(
            {
                "executive_summary": "Refactoring payments/processor.py affects checkout and refunds with HIGH risk.",
                "code_blast_radius": "Touches payments/refund.py, api/routes.py, and tests/test_payments.py.",
                "human_blast_radius": "Team payments-core has 2 open P1s; @alice-chen and @marcus-reed hold primary context.",
                "business_blast_radius": "Customer Checkout (HIGH) depends directly on authorize/capture.",
                "stakeholder_checklist": [
                    {
                        "person": "alice-chen",
                        "reason": "Primary author of PaymentProcessor on owning team payments-core",
                        "urgency": "IMMEDIATE",
                    },
                    {
                        "person": "marcus-reed",
                        "reason": "Co-maintainer of payments/refund.py",
                        "urgency": "BEFORE_MERGE",
                    },
                ],
                "recommended_action": "Add backward-compatible wrapper and run tests/test_payments.py.",
            }
        )

    def infer_business_processes(
        self,
        affected_files: list[str],
        issues: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return {
            "processes": [
                {
                    "name": "Inferred Checkout Pipeline",
                    "risk_level": "CRITICAL",
                    "rationale": "Open P1 checkout timeout references payments/processor.py",
                }
            ],
            "overall_risk": "CRITICAL",
        }


def test_rings_and_build_report_with_mock_llm() -> None:
    """Test Ring 1, 2, 3 outputs, full SimulationReport assembly, and markdown rendering."""
    graph = _StubGraphClient(include_business_processes=True)
    llm = _FakeGeminiClient()

    code_res = run_code_impact(graph, "payments/processor.py", target_symbol="PaymentProcessor")  # type: ignore[arg-type]
    assert "payments/refund.py" in code_res.affected_files
    assert "tests/test_payments.py" in code_res.affected_tests
    assert "api/routes.py" in code_res.downstream_services

    human_res = run_human_impact(graph, code_res.affected_files)  # type: ignore[arg-type]
    assert len(human_res.experts) == 2
    assert human_res.experts[0].signals["authorship_count"] == 18
    assert human_res.experts[0].is_on_owning_team is True
    assert any("2 open P1" in w for w in human_res.team_load_warnings)

    report = build_report(
        graph_client=graph,  # type: ignore[arg-type]
        gemini_client=llm,  # type: ignore[arg-type]
        target_file="payments/processor.py",
        user_question="refactor PaymentProcessor",
    )
    assert isinstance(report, SimulationReport)
    assert report.overall_risk == "HIGH"
    assert report.stakeholder_checklist[0]["person"] == "alice-chen"

    markdown = format_report_markdown(report)
    assert "## 🟠 STIS Impact Simulation Report — `HIGH` Risk" in markdown
    assert "### Executive Summary" in markdown
    assert "### Stakeholder Checklist" in markdown
    assert "| `@alice-chen` |" in markdown


def test_business_impact_llm_fallback() -> None:
    """Verify Ring 3 triggers LLM business inference when no BusinessProcess nodes exist."""
    graph = _StubGraphClient(include_business_processes=False)
    llm = _FakeGeminiClient()
    biz = run_business_impact(graph, ["payments/processor.py"], gemini_client=llm)  # type: ignore[arg-type]
    assert biz.overall_risk == "CRITICAL"
    assert biz.processes[0].name == "Inferred Checkout Pipeline"


def test_gemini_client_truncates_unstructured_context_on_overflow() -> None:
    """Verify GeminiClient retries with smaller unstructured_context on context-limit errors."""

    class _OverflowOnceModel:
        def __init__(self) -> None:
            self.calls = 0

        def generate_content(self, prompt: str, generation_config: Any = None) -> Any:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("Request exceeds max_tokens context length limit")

            class _Resp:
                text = json.dumps(
                    {
                        "executive_summary": "Recovered after truncation.",
                        "code_blast_radius": "payments/processor.py",
                        "human_blast_radius": "@alice-chen",
                        "business_blast_radius": "Checkout",
                        "stakeholder_checklist": [
                            {"person": "alice-chen", "reason": "Owner", "urgency": "IMMEDIATE"}
                        ],
                        "recommended_action": "Proceed carefully",
                    }
                )

            return _Resp()

    mock_model = _OverflowOnceModel()
    client = GeminiClient(api_key="test", model="gemini-4-neon", model_client=mock_model)
    result = client.generate_simulation_report(
        code_impact={"affected_files": ["payments/processor.py"]},
        human_impact={"experts": [{"github_handle": "alice-chen"}]},
        business_impact={"overall_risk": "HIGH"},
        user_question="refactor PaymentProcessor",
        unstructured_context=[{"title": f"Issue #{i}"} for i in range(10)],
    )
    assert mock_model.calls == 2
    assert "Recovered after truncation." in result


def test_cli_offline_and_exact_path_validation(monkeypatch: Any, tmp_path: Path) -> None:
    """Verify CLI simulate --offline renders deterministic markdown and rejects prose targets."""
    from typer.testing import CliRunner

    from stis.cli import main as cli_main

    (tmp_path / "payments").mkdir()
    (tmp_path / "payments" / "processor.py").write_text("def charge():\n    pass\n", encoding="utf-8")

    stub_graph = _StubGraphClient(include_business_processes=True)
    stub_graph.close = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(cli_main, "_build_graph_client", lambda: stub_graph)

    runner = CliRunner()
    bad_res = runner.invoke(
        cli_main.app,
        ["simulate", "refactor PaymentProcessor", "--repo-path", str(tmp_path), "--offline"],
    )
    assert bad_res.exit_code == 1

    ok_res = runner.invoke(
        cli_main.app,
        ["simulate", "payments/processor.py", "--repo-path", str(tmp_path), "--offline"],
    )
    assert ok_res.exit_code == 0
    assert "STIS Impact Simulation Report" in ok_res.stdout
    assert "Customer Checkout" in ok_res.stdout
    assert "@alice-chen" in ok_res.stdout


def test_mcp_resolve_target_and_disabled_push_webhook() -> None:
    """Verify natural-language resolution lives in MCP and webhook push auto-ingest is disabled."""
    from fastapi.testclient import TestClient

    from stis.github_app.webhook import app as webhook_app
    from stis.mcp_server.server import resolve_target

    class _ResolveGraph:
        def run_query(self, query: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
            return [{"file_path": "payments/processor.py", "symbol": "PaymentProcessor", "score": 3}]

    resolved_file, resolved_sym = resolve_target(_ResolveGraph(), "refactor PaymentProcessor")  # type: ignore[arg-type]
    assert resolved_file == "payments/processor.py"
    assert resolved_sym == "PaymentProcessor"

    client = TestClient(webhook_app)
    resp = client.post(
        "/webhook",
        headers={"X-GitHub-Event": "push"},
        json={"ref": "refs/heads/main", "repository": {"full_name": "acme/shop", "default_branch": "main"}},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ignored"
    assert "disabled" in body["reason"].lower()


def test_gemini_client_model_fallback_on_503_and_429(monkeypatch: Any) -> None:
    """Verify GeminiClient sleeps 1s and falls back across models on 503/429 errors."""
    import stis.llm.gemini_client as gc_mod

    slept: list[float] = []
    monkeypatch.setattr(gc_mod.time, "sleep", lambda sec: slept.append(sec))

    class _FallbackModels:
        def __init__(self, fail_all: bool = False) -> None:
            self.called_models: list[str] = []
            self.fail_all = fail_all

        def generate_content(self, *, model: str, contents: str, config: Any = None) -> Any:
            self.called_models.append(model)
            if model == "gemini-3.5-flash-lite":
                raise RuntimeError("503 UNAVAILABLE")
            if model == "gemini-2.0-flash":
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            if self.fail_all:
                raise RuntimeError("503 UNAVAILABLE final")

            class _ParsedResp:
                parsed = gc_mod.SimulationReportSchema(
                    executive_summary="Fallback succeeded on third model.",
                    code_blast_radius="payments/processor.py",
                    human_blast_radius="@alice-chen",
                    business_blast_radius="Instant Refund",
                    stakeholder_checklist=[
                        gc_mod.StakeholderChecklistItemSchema(
                            person="alice-chen",
                            reason="Primary author",
                            urgency="IMMEDIATE",
                        )
                    ],
                    recommended_action="Verify tests",
                )
                text = None

            return _ParsedResp()

    class _FakeGenAIClient:
        def __init__(self, fail_all: bool = False) -> None:
            self.models = _FallbackModels(fail_all=fail_all)

    client = GeminiClient(
        api_key="dummy",
        model=["gemini-3.5-flash-lite", "gemini-2.0-flash", "gemini-1.5-flash"],
    )
    fake_client = _FakeGenAIClient()
    client._client = fake_client
    out = client.generate_simulation_report(
        code_impact={"affected_files": ["payments/processor.py"]},
        human_impact={"experts": [{"github_handle": "alice-chen"}]},
        business_impact={"overall_risk": "CRITICAL"},
        user_question="Test fallback",
    )
    assert "Fallback succeeded on third model." in out
    assert fake_client.models.called_models == [
        "gemini-3.5-flash-lite",
        "gemini-2.0-flash",
        "gemini-1.5-flash",
    ]
    assert slept == [1, 1]

    failing_client = GeminiClient(
        api_key="dummy",
        model=["gemini-3.5-flash-lite", "gemini-2.0-flash"],
    )
    failing_client._client = _FakeGenAIClient(fail_all=True)
    try:
        failing_client.generate_simulation_report(
            code_impact={"affected_files": ["payments/processor.py"]},
            human_impact={"experts": [{"github_handle": "alice-chen"}]},
            business_impact={"overall_risk": "CRITICAL"},
            user_question="Test all fail",
        )
        raise AssertionError("Expected RuntimeError when all fallback models fail")
    except RuntimeError as exc:
        assert "429 RESOURCE_EXHAUSTED" in str(exc)
