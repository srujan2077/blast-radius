"""Phase 3 smoke test: verify Gemini structured JSON output for SimulationReport."""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from stis.config import get_settings
from stis.llm.gemini_client import GeminiClient, SimulationReportSchema
from stis.simulate.business_impact import BusinessImpactResult, BusinessProcess
from stis.simulate.code_impact import CodeImpactResult
from stis.simulate.human_impact import Expert, HumanImpactResult


def main() -> int:
    """Invoke GeminiClient.generate_simulation_report with fake structured inputs."""
    settings = get_settings()
    code_impact = CodeImpactResult(
        affected_files=["payments/processor.py"],
        affected_functions=["authorize"],
        affected_tests=[],
        downstream_services=[],
        target_file="payments/processor.py",
        target_symbol="PaymentProcessor",
    )
    human_impact = HumanImpactResult(
        experts=[
            Expert(
                github_handle="alice-chen",
                email="alice-chen@acme-commerce.dev",
                team="payments-core",
                expertise_score=85.0,
                signals={"authorship_count": 22, "review_count": 0, "incident_count": 0},
                is_on_owning_team=True,
            )
        ],
        owning_teams=[],
        team_load_warnings=[],
    )
    business_impact = BusinessImpactResult(
        processes=[
            BusinessProcess(
                name="Instant Refund",
                risk_level="CRITICAL",
                rationale="Powered by payments/processor.py with SLA tag.",
                owner_team="payments-core",
            )
        ],
        overall_risk="CRITICAL",
        rationale="Derived from Instant Refund SLA business process.",
    )
    user_question = "What breaks if I refactor PaymentProcessor.authorize in payments/processor.py?"

    try:
        client = GeminiClient(
            api_key=settings.GEMINI_API_KEY,
            model=settings.gemini_models,
        )
        raw_json = client.generate_simulation_report(
            code_impact=code_impact,
            human_impact=human_impact,
            business_impact=business_impact,
            user_question=user_question,
            unstructured_context=[],
        )
        report = SimulationReportSchema.model_validate_json(raw_json)
        print(json.dumps(report.model_dump(), indent=2))
        print("LLM SMOKE OK")
        return 0
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
