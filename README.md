# STIS — Socio-Technical Impact Simulator

> **"If I change this code, what breaks — in code, in people, and in the business?"**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)
[![Graph: Neo4j / Memgraph](https://img.shields.io/badge/Graph-Neo4j%20%7C%20Memgraph-008CC1.svg)](https://neo4j.com/)
[![MCP Ready](https://img.shields.io/badge/MCP-Stdio%20Server-purple.svg)](https://modelcontextprotocol.io/)

## The Problem

AI coding assistants now write, refactor, and generate pull requests at unprecedented speed. Yet **understanding the true blast radius of a change remains dangerously manual and fragmented**:

- Static analyzers tell you which files import a module, **not** which files historically break together in silent co-changes.
- `git blame` tells you who touched line 42 last, **not** who actually reviewed every incident-prone PR or which owning team is already buried under three open P1 pages.
- Issue trackers and PR threads contain the tribal knowledge connecting `payments/processor.py` to **Checkout Revenue** or **Enterprise Settlement SLA**, **not** your IDE.

**STIS (Socio-Technical Impact Simulator)** unifies:
1. **Ring 1 — Code Dependency Graph**: Tree-sitter AST (`CALLS`, `IMPORTS`) + temporal `CO_CHANGED_WITH` edges.
2. **Ring 2 — Social & Organizational Graph**: Authorship, PR reviews, incident resolution, expertise scores, `CODEOWNERS`, and live team load.
3. **Ring 3 — Business Impact Graph**: Linked issues, business processes (`POWERS`, `REFERENCES`), and Gemini-powered business process inference.

Into a single Neo4j / Memgraph property graph — and synthesizes an actionable **Simulation Report** with a concrete stakeholder checklist before you merge.

---

## Demo Output: `stis simulate payments/processor.py --offline`

Actual output captured from the Phase 5 offline simulation against the seeded demo repository:

```markdown
## 🔴 STIS Impact Simulation Report — `CRITICAL` Risk

**Target:** `payments/processor.py`
**Change / Question:** Impact simulation for `payments/processor.py` (repo: C:\Users\sruja\AppData\Local\Temp\demo-repo)

### Executive Summary
Changing `payments/processor.py` affects 5 file(s), 1 test suite(s), and carries CRITICAL overall business risk. Primary experts: alice-chen, marcus-reed, priya-patel.

### Ring 1: Code Blast Radius
Affected files (5): api/routes.py, billing/worker.py, payments/processor.py, payments/refund.py, tests/test_payments.py. Affected functions (11): __init__, authorize, calculate_refund_fee, capture, charge, checkout_route, process_refund, reconcile_invoices, refund_route, test_charge_and_checkout, test_refund_and_reconcile. Downstream services: api/routes.py, billing/worker.py. Affected tests: tests/test_payments.py.

### Ring 2: Human & Team Blast Radius
Ranked experts: alice-chen, marcus-reed, priya-patel. Involved teams: none mapped. No team load warnings.

### Ring 3: Business Blast Radius
Overall risk: CRITICAL. Impacted processes: Instant Refund (CRITICAL). Rationale: Derived directly from BusinessProcess graph relationships.

### Stakeholder Checklist

| Person | Reason | Urgency |
| :--- | :--- | :--- |
| `@alice-chen` | Expertise score 372.4 (commits=54, reviews=0, incidents=0) | **IMMEDIATE** |
| `@marcus-reed` | Expertise score 59.6 (commits=26, reviews=0, incidents=0) | **BEFORE_MERGE** |
| `@priya-patel` | Expertise score 41.1 (commits=18, reviews=0, incidents=0) | **BEFORE_MERGE** |
| `@devon-kim` | Expertise score 24.0 (commits=11, reviews=0, incidents=0) | **FYI** |
| `@elena-vance` | Expertise score 2.9 (commits=2, reviews=0, incidents=0) | **FYI** |

### Recommended Action
Run targeted tests (tests/test_payments.py) and obtain review from alice-chen, marcus-reed, priya-patel before merging changes to `payments/processor.py`.
```

---

## Architecture

```
+-------------------------------------------------------------------------+
|                           INGESTION PIPELINE                            |
|                                                                         |
|  +------------------+   +--------------------+   +-------------------+  |
|  |   GitIngestor    |   |   ASTIngestor      |   |  GitHubIngestor   |  |
|  |  (GitPython)     |   |  (Tree-sitter)     |   |   (githubkit)     |  |
|  |                  |   |                    |   |                   |  |
|  | - Commits        |   | - .py / .ts / .tsx |   | - PRs & Reviews   |  |
|  | - Blame %        |   | - CALLS edges      |   | - Issues & Refs   |  |
|  | - Co-changes     |   | - IMPORTS edges    |   | - Teams/CODEOWNERS|  |
|  +--------+---------+   +---------+----------+   +---------+---------+  |
|           |                       |                        |            |
+-----------|-----------------------|------------------------|------------+
            v                       v                        v
+-------------------------------------------------------------------------+
|                  UNIFIED SOCIO-TECHNICAL PROPERTY GRAPH                 |
|                      (Neo4j 5 / Memgraph via Bolt)                      |
|                                                                         |
|  Nodes: File, Function, Class, Person, Team, Issue, BusinessProcess,    |
|         Incident, PR                                                    |
|  Edges: CALLS, IMPORTS, CO_CHANGED_WITH, AUTHORED, REVIEWED,            |
|         EXPERTISE_IN, MEMBER_OF, OWNS, REFERENCES, POWERS, MODIFIES     |
+------------------------------------+------------------------------------+
                                     |
        +----------------------------+----------------------------+
        v                            v                            v
+---------------+           +----------------+           +----------------+
|    Ring 1     |           |     Ring 2     |           |     Ring 3     |
|  Code Impact  |           |  Human Impact  |           | Business Impact|
|  Traversal    |           |  Experts/Load  |           | Process/Gemini |
+-------+-------+           +--------+-------+           +--------+-------+
        |                            |                            |
        +----------------------------+----------------------------+
                                     v
+-------------------------------------------------------------------------+
|                        GEMINI SIMULATION ENGINE                         |
|           Structured JSON Synthesis -> Stakeholder Checklist            |
+------------+-----------------------+-----------------------+------------+
             |                       |                       |
             v                       v                       v
      +-------------+        +---------------+       +---------------+
      |  Typer CLI  |        |  MCP Server   |       |  GitHub App   |
      |   (Rich)    |        |   (stdio)     |       | FastAPI/Checks|
      +-------------+        +---------------+       +---------------+
```

---

## Quick Start

### 1. Start Neo4j Desktop & Configure `.env`

1. Open **Neo4j Desktop**, create or select a local DBMS, and start it so Bolt is listening on `bolt://localhost:7687` (Status: **RUNNING**).
2. Create your `.env` file from `.env.example` and configure your credentials:

```bash
cp .env.example .env
# Edit .env and set:
#   NEO4J_URI=bolt://localhost:7687
#   NEO4J_USER=neo4j
#   NEO4J_PASSWORD=<your-neo4j-desktop-password>
#   GEMINI_API_KEY=<optional-google-gemini-api-key>
#   GEMINI_MODEL=gemini-3.5-flash-lite
```

3. Verify Bolt connectivity and schema DDL:

```bash
python scripts/smoke_graph.py
```

### 2. Install STIS Locally

```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
pip install -e .
```

### 3. Run the 60-Second Demo

Seed a 50-commit e-commerce Git repository into your temp directory (also seeds three `BusinessProcess` nodes and `POWERS` edges into Neo4j), ingest it, and run an offline simulation:

```bash
python demo/seed_demo_repo.py
# Note the printed repository path, e.g. C:\Users\<user>\AppData\Local\Temp\demo-repo or /tmp/demo-repo
stis ingest --repo-path <demo-repo-path>
stis simulate payments/processor.py --repo-path <demo-repo-path> --offline
```

> **Note:** The CLI `stis simulate` command requires an exact repository-relative file path (such as `payments/processor.py`). Use `--offline` to synthesize the markdown report purely from deterministic graph rings without requiring `GEMINI_API_KEY`. Omit `--offline` when `GEMINI_API_KEY` is configured to generate Gemini-written executive summaries.

### 4. Run the GitHub App Webhook Server

```bash
stis serve-webhook --port 8000
```

> **MVP Ingestion Note:** Automatic incremental graph ingestion on GitHub `push` webhook events is intentionally disabled until `last_ingested_sha` watermark tracking is added. Run `stis ingest --repo-path <path>` manually to update the graph.

### 5. Connect to AI Assistants via MCP

Add STIS as an MCP `stdio` server in your AI client configuration (natural-language target resolution such as `"refactor PaymentProcessor"` is supported in MCP `simulate_impact`):

```json
{
  "mcpServers": {
    "stis": {
      "command": "stis",
      "args": ["mcp-server"]
    }
  }
}
```

Available MCP tools:
- `simulate_impact(repo, target, question)` — full 3-ring impact report
- `find_expert(repo, file_path)` — ranked expertise & signals
- `get_team_load(repo, team)` — open P1s and on-call load

---

## Roadmap

1. **Phase 1 — Core Graph & Local Ingestion**: Neo4j/Memgraph schema, Git history & blame mining, Tree-sitter AST ingestion for Python & TypeScript.
2. **Phase 2 — Social & GitHub Context**: Async `githubkit` ingestion for PR reviews, issue file references, org teams, and `CODEOWNERS` ownership globs.
3. **Phase 3 — 3-Ring Simulation & Gemini Synthesis**: Code, Human, and Business impact traversal with structured Gemini simulation reports and stakeholder checklists.
4. **Phase 4 — Developer Surfaces**: Typer + Rich CLI, FastAPI GitHub App webhook receiver (PR comments + Check Runs), and `stdio` MCP server.
5. **Phase 5 — Multi-Language & Incident Telemetry**: Go, Rust, and Java Tree-sitter grammars plus PagerDuty/Opsgenie live incident & availability feeds.
6. **Phase 6 — Predictive Drift & Policy Gates**: Historical simulation accuracy scoring, Slack notifications, and automated merge-freeze policies during P1 spikes.

---

## Contributing

Contributions are welcome! To contribute:

1. Fork the repository and create a feature branch (`git checkout -b feat/my-change`).
2. Install development dependencies: `pip install -e ".[dev]"`.
3. Add or update unit tests in `tests/`.
4. Verify the test suite passes: `pytest`.
5. Submit a pull request explaining the socio-technical scope of your change.

---

## License

Released under the [MIT License](https://opensource.org/licenses/MIT).
