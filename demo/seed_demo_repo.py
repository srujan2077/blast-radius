"""Generate a realistic e-commerce demo Git repository with 50 commits for STIS."""

from __future__ import annotations

import argparse
import os
import random
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import git

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from stis.config import get_settings
from stis.graph.client import Neo4jClient

DEFAULT_OUTPUT_DIR = Path(tempfile.gettempdir()) / "demo-repo"

AUTHORS: list[tuple[str, str, int]] = [
    ("Alice Chen", "alice-chen@acme-commerce.dev", 22),
    ("Marcus Reed", "marcus-reed@acme-commerce.dev", 13),
    ("Priya Patel", "priya-patel@acme-commerce.dev", 8),
    ("Devon Kim", "devon-kim@acme-commerce.dev", 5),
    ("Elena Vance", "elena-vance@acme-commerce.dev", 2),
]

BASE_FILES: dict[str, str] = {
    "CODEOWNERS": (
        "# Socio-technical ownership mapping for STIS demo\n"
        "/payments/ @acme/payments-core\n"
        "/billing/ @acme/billing-ops\n"
        "/api/ @acme/platform-api\n"
        "/tests/ @acme/payments-core\n"
    ),
    "payments/__init__.py": '"""Payment processing package."""\n',
    "payments/processor.py": (
        '"""Core payment gateway processor."""\n\n'
        "from __future__ import annotations\n\n"
        "from dataclasses import dataclass\n\n\n"
        "@dataclass\n"
        "class ChargeResult:\n"
        '    """Result of a payment authorization or capture call."""\n\n'
        "    transaction_id: str\n"
        "    status: str\n"
        "    amount_cents: int\n\n\n"
        "class PaymentProcessor:\n"
        '    """Handles card authorization, capture, and direct charges."""\n\n'
        '    def __init__(self, gateway_url: str = "https://gateway.acme.internal") -> None:\n'
        "        self.gateway_url = gateway_url\n\n"
        "    def authorize(self, order_id: str, amount_cents: int) -> ChargeResult:\n"
        '        """Authorize funds on a customer payment method."""\n'
        "        if amount_cents <= 0:\n"
        '            raise ValueError("amount_cents must be positive")\n'
        '        return ChargeResult(transaction_id=f"auth_{order_id}", status="authorized", amount_cents=amount_cents)\n\n'
        "    def capture(self, transaction_id: str, amount_cents: int) -> ChargeResult:\n"
        '        """Capture previously authorized funds."""\n'
        '        return ChargeResult(transaction_id=transaction_id, status="captured", amount_cents=amount_cents)\n\n'
        "    def charge(self, order_id: str, amount_cents: int) -> ChargeResult:\n"
        '        """Authorize and immediately capture funds."""\n'
        "        auth = self.authorize(order_id, amount_cents)\n"
        "        return self.capture(auth.transaction_id, amount_cents)\n"
    ),
    "payments/refund.py": (
        '"""Automated customer refund workflows."""\n\n'
        "from __future__ import annotations\n\n"
        "from payments.processor import ChargeResult, PaymentProcessor\n\n\n"
        "def calculate_refund_fee(amount_cents: int, restocking_bps: int = 0) -> int:\n"
        '    """Compute optional restocking fee in cents."""\n'
        "    return (amount_cents * restocking_bps) // 10000\n\n\n"
        "def process_refund(\n"
        "    processor: PaymentProcessor,\n"
        "    order_id: str,\n"
        "    amount_cents: int,\n"
        ") -> ChargeResult:\n"
        '    """Issue a refund using the shared PaymentProcessor gateway."""\n'
        "    fee = calculate_refund_fee(amount_cents)\n"
        "    net_amount = max(1, amount_cents - fee)\n"
        "    auth = processor.authorize(f'refund_{order_id}', net_amount)\n"
        '    return ChargeResult(transaction_id=auth.transaction_id, status="refunded", amount_cents=net_amount)\n'
    ),
    "billing/__init__.py": '"""Billing and ledger reconciliation workers."""\n',
    "billing/worker.py": (
        '"""Asynchronous nightly billing and merchant settlement worker."""\n\n'
        "from __future__ import annotations\n\n"
        "from payments.processor import ChargeResult, PaymentProcessor\n\n\n"
        "def reconcile_invoices(invoices: list[tuple[str, int]]) -> list[ChargeResult]:\n"
        '    """Capture pending authorized invoices in batch."""\n'
        "    processor = PaymentProcessor()\n"
        "    results: list[ChargeResult] = []\n"
        "    for invoice_id, amount_cents in invoices:\n"
        "        results.append(processor.capture(f'inv_{invoice_id}', amount_cents))\n"
        "    return results\n"
    ),
    "api/__init__.py": '"""Public HTTP API routes."""\n',
    "api/routes.py": (
        '"""HTTP endpoint handlers for checkout and refunds."""\n\n'
        "from __future__ import annotations\n\n"
        "from payments.processor import PaymentProcessor\n"
        "from payments.refund import process_refund\n\n\n"
        "def checkout_route(order_id: str, amount_cents: int) -> dict[str, object]:\n"
        '    """Execute customer checkout charge."""\n'
        "    processor = PaymentProcessor()\n"
        "    result = processor.charge(order_id, amount_cents)\n"
        '    return {"transaction_id": result.transaction_id, "status": result.status}\n\n\n'
        "def refund_route(order_id: str, amount_cents: int) -> dict[str, object]:\n"
        '    """Execute customer refund request."""\n'
        "    processor = PaymentProcessor()\n"
        "    result = process_refund(processor, order_id, amount_cents)\n"
        '    return {"transaction_id": result.transaction_id, "status": result.status}\n'
    ),
    "tests/__init__.py": "",
    "tests/test_payments.py": (
        '"""Unit tests for payments, refunds, and billing worker."""\n\n'
        "from api.routes import checkout_route, refund_route\n"
        "from billing.worker import reconcile_invoices\n"
        "from payments.processor import PaymentProcessor\n\n\n"
        "def test_charge_and_checkout() -> None:\n"
        "    processor = PaymentProcessor()\n"
        '    res = processor.charge("ord-1", 2500)\n'
        '    assert res.status == "captured"\n'
        '    assert checkout_route("ord-2", 1200)["status"] == "captured"\n\n\n'
        "def test_refund_and_reconcile() -> None:\n"
        '    assert refund_route("ord-3", 500)["status"] == "refunded"\n'
        '    batch = reconcile_invoices([("100", 900)])\n'
        '    assert batch[0].status == "captured"\n'
    ),
}

CO_CHANGE_CLUSTERS: list[tuple[list[str], str]] = [
    (
        ["payments/processor.py", "payments/refund.py"],
        "fix(payments): align refund idempotency with PaymentProcessor.authorize",
    ),
    (
        ["payments/processor.py", "billing/worker.py"],
        "feat(billing): propagate capture retry metadata from PaymentProcessor",
    ),
    (
        ["payments/processor.py", "api/routes.py", "tests/test_payments.py"],
        "feat(checkout): validate positive charge amounts across checkout route",
    ),
    (
        ["payments/refund.py", "api/routes.py", "tests/test_payments.py"],
        "fix(refunds): handle restocking fee rounding in refund endpoint",
    ),
    (
        ["billing/worker.py", "tests/test_payments.py"],
        "perf(billing): batch nightly settlement invoice capture loop",
    ),
    (
        ["payments/processor.py"],
        "refactor(payments): tighten gateway timeout guards in PaymentProcessor",
    ),
]


def _remove_readonly(func: Callable[..., object], path: str, exc_info: object) -> None:
    """Clear read-only attributes on Windows before removing files."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _clean_directory(target: Path) -> None:
    """Safely recreate a clean target directory."""
    if target.exists():
        shutil.rmtree(target, onerror=_remove_readonly)
    target.mkdir(parents=True, exist_ok=True)


def seed_demo_repo(
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    total_commits: int = 50,
    bare_remote: Path | None = None,
) -> Path:
    """Create a synthetic e-commerce Git repo with multi-author history and co-changes.

    Args:
        output_dir: Destination directory for the generated repository.
        total_commits: Number of commits to generate (default 50).
        bare_remote: Optional path to a bare Git repository to push ``main`` into.

    Returns:
        Path to the initialized demo repository.
    """
    _clean_directory(output_dir)
    repo = git.Repo.init(output_dir, initial_branch="main")
    rng = random.Random(42)

    for rel_path, content in BASE_FILES.items():
        dest = output_dir / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")

    author_pool: list[tuple[str, str]] = []
    for name, email, count in AUTHORS:
        author_pool.extend([(name, email)] * count)
    rng.shuffle(author_pool)
    while len(author_pool) < total_commits:
        author_pool.append(AUTHORS[0][:2])

    start_dt = datetime.now(timezone.utc) - timedelta(days=150)

    def commit_with_actor(
        paths: list[str],
        message: str,
        name: str,
        email: str,
        commit_dt: datetime,
    ) -> None:
        actor = git.Actor(name, email)
        repo.index.add(paths)
        repo.index.commit(
            message,
            author=actor,
            committer=actor,
            author_date=commit_dt,
            commit_date=commit_dt,
        )

    first_name, first_email = AUTHORS[0][0], AUTHORS[0][1]
    commit_with_actor(
        list(BASE_FILES.keys()),
        "chore: bootstrap e-commerce payments, billing, and API service",
        first_name,
        first_email,
        start_dt,
    )

    for idx in range(1, total_commits):
        name, email = author_pool[idx]
        cluster_files, base_msg = CO_CHANGE_CLUSTERS[idx % len(CO_CHANGE_CLUSTERS)]
        commit_dt = start_dt + timedelta(days=idx * 2, hours=idx % 12)

        for rel_path in cluster_files:
            file_path = output_dir / rel_path
            existing = file_path.read_text(encoding="utf-8")
            marker = f"# rev-{idx:02d}: updated by {email.split('@')[0]}\n"
            file_path.write_text(existing + marker, encoding="utf-8")

        commit_with_actor(
            cluster_files,
            f"{base_msg} (#{100 + idx})",
            name,
            email,
            commit_dt,
        )

    if bare_remote is not None:
        _clean_directory(bare_remote)
        git.Repo.init(bare_remote, bare=True)
        origin = repo.create_remote("origin", str(bare_remote))
        origin.push("main:main")

    return output_dir


def seed_business_processes() -> None:
    """Seed three BusinessProcess nodes and POWERS edges directly into Neo4j via Cypher."""
    settings = get_settings()
    client = Neo4jClient(
        uri=settings.NEO4J_URI,
        user=settings.NEO4J_USER,
        password=settings.NEO4J_PASSWORD,
        database=settings.NEO4J_DATABASE,
    )
    try:
        client.init_schema()
        processes = [
            {
                "name": "Instant Refund",
                "sla_tag": True,
                "customer_impact_score": 0.9,
                "criticality": "CRITICAL",
                "description": "Real-time customer refund processing under checkout SLA.",
                "owner_team": "payments-core",
            },
            {
                "name": "Subscription Renewal",
                "sla_tag": False,
                "customer_impact_score": 0.7,
                "criticality": "HIGH",
                "description": "Recurring subscription billing and card renewal workflow.",
                "owner_team": "billing-ops",
            },
            {
                "name": "Invoice Generation",
                "sla_tag": False,
                "customer_impact_score": 0.5,
                "criticality": "MEDIUM",
                "description": "Automated merchant invoice generation and ledger reconciliation.",
                "owner_team": "billing-ops",
            },
        ]
        for proc in processes:
            client.run_query(
                """
                MERGE (bp:BusinessProcess {name: $name})
                SET bp.sla_tag = $sla_tag,
                    bp.customer_impact_score = $customer_impact_score,
                    bp.criticality = $criticality,
                    bp.description = $description,
                    bp.owner_team = $owner_team
                RETURN bp
                """.strip(),
                proc,
            )

        for file_path in ("payments/processor.py", "payments/refund.py"):
            client.run_query(
                """
                MERGE (f:File {path: $file_path})
                ON CREATE SET f.language = 'python', f.last_modified = '', f.is_test = false
                WITH f
                MATCH (bp:BusinessProcess {name: 'Instant Refund'})
                MERGE (f)-[r:POWERS]->(bp)
                SET r.criticality = 'CRITICAL'
                RETURN r
                """.strip(),
                {"file_path": file_path},
            )
    finally:
        client.close()


def main() -> None:
    """CLI entry point for generating the STIS launch demo repository."""
    parser = argparse.ArgumentParser(
        description="Seed a realistic 50-commit e-commerce repo for STIS demos."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Target directory for the demo repository (default: system temp demo-repo).",
    )
    parser.add_argument(
        "--commits",
        type=int,
        default=50,
        help="Total number of commits to generate (default: 50).",
    )
    parser.add_argument(
        "--bare-remote",
        type=Path,
        default=None,
        help="Optional local bare Git repo path to push main branch to.",
    )
    args = parser.parse_args()

    repo_dir = seed_demo_repo(
        output_dir=args.output_dir,
        total_commits=args.commits,
        bare_remote=args.bare_remote,
    )
    seed_business_processes()
    print(f"Seeded {args.commits}-commit demo repository at: {repo_dir}")
    print("Seeded BusinessProcess nodes and POWERS edges into Neo4j.")
    print("Next steps:")
    print(f"  stis ingest --repo-path {repo_dir}")
    print(f"  stis simulate payments/processor.py --repo-path {repo_dir} --offline")


if __name__ == "__main__":
    main()
