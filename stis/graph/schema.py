"""Property graph node/edge definitions and property schemas for STIS."""

NODE_TYPES: list[str] = [
    "File",
    "Function",
    "Class",
    "Person",
    "Team",
    "Issue",
    "BusinessProcess",
    "Incident",
    "PR",
]

EDGE_TYPES: list[str] = [
    "CALLS",
    "IMPORTS",
    "AUTHORED",
    "REVIEWED",
    "CO_CHANGED_WITH",
    "EXPERTISE_IN",
    "MEMBER_OF",
    "OWNS",
    "REFERENCES",
    "POWERS",
    "RESOLVED",
    "AFFECTED",
    "MODIFIES",
]

EXPERTISE_SOURCES: frozenset[str] = frozenset({"authorship", "review", "incident"})

NODE_PROPERTIES: dict[str, dict[str, str]] = {
    "File": {
        "path": "str",
        "language": "str",
        "last_modified": "str",
        "is_test": "bool",
    },
    "Function": {
        "id": "str",
        "name": "str",
        "file_path": "str",
        "start_line": "int",
        "end_line": "int",
    },
    "Class": {
        "id": "str",
        "name": "str",
        "file_path": "str",
        "start_line": "int",
        "end_line": "int",
    },
    "Person": {
        "github_handle": "str",
        "email": "str",
        "team": "str",
        "availability_status": "str",
    },
    "Team": {
        "name": "str",
        "open_p1_count": "int",
        "on_call": "str",
    },
    "Issue": {
        "id": "str",
        "number": "int",
        "title": "str",
        "body": "str",
        "priority": "str",
        "state": "str",
        "labels": "list[str]",
    },
    "BusinessProcess": {
        "name": "str",
        "criticality": "str",
        "description": "str",
        "owner_team": "str",
    },
    "Incident": {
        "id": "str",
        "title": "str",
        "severity": "str",
        "occurred_at": "str",
        "resolved_at": "str",
    },
    "PR": {
        "number": "int",
        "title": "str",
        "body": "str",
        "state": "str",
        "author": "str",
        "created_at": "str",
    },
}

EDGE_PROPERTIES: dict[str, dict[str, str]] = {
    "CALLS": {"line": "int"},
    "IMPORTS": {"module": "str"},
    "AUTHORED": {"commit_count": "int"},
    "REVIEWED": {"state": "str", "submitted_at": "str"},
    "CO_CHANGED_WITH": {"weight": "int"},
    "EXPERTISE_IN": {"score": "float", "source": "str", "count": "int"},
    "MEMBER_OF": {"role": "str"},
    "OWNS": {"pattern": "str"},
    "REFERENCES": {"context": "str"},
    "POWERS": {"criticality": "str"},
    "RESOLVED": {"resolved_at": "str"},
    "AFFECTED": {"severity": "str"},
    "MODIFIES": {"additions": "int", "deletions": "int"},
}

SCHEMA_CONSTRAINTS: list[tuple[str, str]] = [
    ("File", "path"),
    ("Person", "github_handle"),
    ("Issue", "id"),
    ("Team", "name"),
    ("Function", "id"),
    ("Class", "id"),
    ("BusinessProcess", "name"),
    ("PR", "number"),
]
