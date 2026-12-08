"""Cypher query builder functions returning (query, params) tuples."""

from __future__ import annotations

from typing import Any

from stis.graph.schema import EXPERTISE_SOURCES


def _is_test_path(path: str) -> bool:
    """Return True if a file path appears to belong to a test suite."""
    lowered = path.replace("\\", "/").lower()
    return any(
        token in lowered
        for token in ("/tests/", "tests/", "test_", "_test.", ".spec.", ".test.")
    )


def upsert_file(
    path: str,
    language: str,
    last_modified: str,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query and params to upsert a File node."""
    normalized = path.replace("\\", "/").lstrip("./")
    query = """
    MERGE (f:File {path: $path})
    SET f.language = CASE WHEN $language <> '' THEN $language ELSE coalesce(f.language, 'unknown') END,
        f.last_modified = CASE WHEN $last_modified <> '' THEN $last_modified ELSE coalesce(f.last_modified, '') END,
        f.is_test = $is_test
    RETURN f
    """
    return query.strip(), {
        "path": normalized,
        "language": language,
        "last_modified": last_modified,
        "is_test": _is_test_path(normalized),
    }


def upsert_person(
    handle: str,
    email: str = "",
    team: str = "",
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query and params to upsert a Person node."""
    query = """
    MERGE (p:Person {github_handle: $handle})
    SET p.email = CASE WHEN $email <> '' THEN $email ELSE coalesce(p.email, '') END,
        p.team = CASE WHEN $team <> '' THEN $team ELSE coalesce(p.team, '') END,
        p.availability_status = coalesce(p.availability_status, 'available')
    RETURN p
    """
    return query.strip(), {"handle": handle, "email": email, "team": team}


def upsert_team(name: str) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query and params to upsert a Team node."""
    query = """
    MERGE (t:Team {name: $name})
    SET t.open_p1_count = coalesce(t.open_p1_count, 0),
        t.on_call = coalesce(t.on_call, '')
    RETURN t
    """
    return query.strip(), {"name": name}


def upsert_function(
    name: str,
    file_path: str,
    start_line: int,
    end_line: int,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query and params to upsert a Function node."""
    normalized = file_path.replace("\\", "/").lstrip("./")
    func_id = f"{normalized}:{name}:{start_line}"
    query = """
    MERGE (fn:Function {id: $id})
    SET fn.name = $name,
        fn.file_path = $file_path,
        fn.start_line = $start_line,
        fn.end_line = $end_line
    RETURN fn
    """
    return query.strip(), {
        "id": func_id,
        "name": name,
        "file_path": normalized,
        "start_line": start_line,
        "end_line": end_line,
    }


def upsert_class(
    name: str,
    file_path: str,
    start_line: int,
    end_line: int,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query and params to upsert a Class node."""
    normalized = file_path.replace("\\", "/").lstrip("./")
    class_id = f"{normalized}:{name}:{start_line}"
    query = """
    MERGE (c:Class {id: $id})
    SET c.name = $name,
        c.file_path = $file_path,
        c.start_line = $start_line,
        c.end_line = $end_line
    RETURN c
    """
    return query.strip(), {
        "id": class_id,
        "name": name,
        "file_path": normalized,
        "start_line": start_line,
        "end_line": end_line,
    }


def link_calls(
    caller_func_id: str,
    callee_func_id: str,
    caller_file: str,
    callee_file: str,
    line: int = 0,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query linking Function->Function and File->File CALLS edges."""
    query = """
    MATCH (caller_fn:Function {id: $caller_func_id})
    MATCH (callee_fn:Function {id: $callee_func_id})
    MERGE (caller_fn)-[r:CALLS]->(callee_fn)
    SET r.line = $line
    WITH r
    MATCH (f1:File {path: $caller_file})
    MATCH (f2:File {path: $callee_file})
    WHERE f1.path <> f2.path
    MERGE (f1)-[fr:CALLS]->(f2)
    SET fr.line = $line
    RETURN r
    """
    return query.strip(), {
        "caller_func_id": caller_func_id,
        "callee_func_id": callee_func_id,
        "caller_file": caller_file.replace("\\", "/").lstrip("./"),
        "callee_file": callee_file.replace("\\", "/").lstrip("./"),
        "line": line,
    }


def link_imports(
    source_file: str,
    target_file: str,
    module: str = "",
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query linking two File nodes with an IMPORTS edge."""
    query = """
    MERGE (src:File {path: $source_file})
    MERGE (dst:File {path: $target_file})
    MERGE (src)-[r:IMPORTS]->(dst)
    SET r.module = $module
    RETURN r
    """
    return query.strip(), {
        "source_file": source_file.replace("\\", "/").lstrip("./"),
        "target_file": target_file.replace("\\", "/").lstrip("./"),
        "module": module,
    }


def link_authored(
    person_handle: str,
    file_path: str,
    commit_count: int = 1,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query incrementing an AUTHORED edge from Person to File."""
    normalized = file_path.replace("\\", "/").lstrip("./")
    query = """
    MERGE (p:Person {github_handle: $person_handle})
    MERGE (f:File {path: $file_path})
    MERGE (p)-[r:AUTHORED]->(f)
    SET r.commit_count = coalesce(r.commit_count, 0) + $commit_count
    RETURN r
    """
    return query.strip(), {
        "person_handle": person_handle,
        "file_path": normalized,
        "commit_count": commit_count,
    }


def link_co_changed(
    file_a: str,
    file_b: str,
    weight: int = 1,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query incrementing a canonical CO_CHANGED_WITH edge."""
    norm_a = file_a.replace("\\", "/").lstrip("./")
    norm_b = file_b.replace("\\", "/").lstrip("./")
    first, second = sorted((norm_a, norm_b))
    query = """
    MERGE (fa:File {path: $file_a})
    MERGE (fb:File {path: $file_b})
    MERGE (fa)-[r:CO_CHANGED_WITH]->(fb)
    SET r.weight = coalesce(r.weight, 0) + $weight
    RETURN r
    """
    return query.strip(), {"file_a": first, "file_b": second, "weight": weight}


def link_expertise(
    person_handle: str,
    file_path: str,
    score: float,
    source: str,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query upserting an EXPERTISE_IN edge for a given source."""
    if source not in EXPERTISE_SOURCES:
        raise ValueError(
            f"Invalid expertise source {source!r}; expected one of {sorted(EXPERTISE_SOURCES)}"
        )
    normalized = file_path.replace("\\", "/").lstrip("./")
    query = """
    MERGE (p:Person {github_handle: $person_handle})
    MERGE (f:File {path: $file_path})
    MERGE (p)-[r:EXPERTISE_IN {source: $source}]->(f)
    SET r.score = CASE
            WHEN $source = 'authorship' THEN $score
            ELSE coalesce(r.score, 0.0) + $score
        END,
        r.count = coalesce(r.count, 0) + 1
    RETURN r
    """
    return query.strip(), {
        "person_handle": person_handle,
        "file_path": normalized,
        "score": float(score),
        "source": source,
    }


def upsert_pr(
    number: int,
    title: str,
    body: str,
    state: str,
    author: str,
    created_at: str,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query to upsert a PR node and author relationship."""
    query = """
    MERGE (pr:PR {number: $number})
    SET pr.title = $title,
        pr.body = $body,
        pr.state = $state,
        pr.author = $author,
        pr.created_at = $created_at
    WITH pr
    MERGE (p:Person {github_handle: $author})
    MERGE (p)-[r:AUTHORED]->(pr)
    SET r.commit_count = coalesce(r.commit_count, 1)
    RETURN pr
    """
    return query.strip(), {
        "number": number,
        "title": title,
        "body": body or "",
        "state": state,
        "author": author,
        "created_at": created_at,
    }


def link_pr_modifies(
    pr_number: int,
    file_path: str,
    additions: int = 0,
    deletions: int = 0,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query linking a PR node to a modified File node."""
    normalized = file_path.replace("\\", "/").lstrip("./")
    query = """
    MERGE (pr:PR {number: $pr_number})
    MERGE (f:File {path: $file_path})
    MERGE (pr)-[r:MODIFIES]->(f)
    SET r.additions = $additions,
        r.deletions = $deletions
    RETURN r
    """
    return query.strip(), {
        "pr_number": pr_number,
        "file_path": normalized,
        "additions": additions,
        "deletions": deletions,
    }


def link_reviewed(
    person_handle: str,
    pr_number: int,
    state: str = "COMMENTED",
    submitted_at: str = "",
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query linking a reviewer Person to a PR node."""
    query = """
    MERGE (p:Person {github_handle: $person_handle})
    MERGE (pr:PR {number: $pr_number})
    MERGE (p)-[r:REVIEWED]->(pr)
    SET r.state = $state,
        r.submitted_at = $submitted_at
    RETURN r
    """
    return query.strip(), {
        "person_handle": person_handle,
        "pr_number": pr_number,
        "state": state,
        "submitted_at": submitted_at,
    }


def upsert_issue(
    issue_id: str,
    number: int,
    title: str,
    body: str,
    priority: str,
    state: str,
    labels: list[str],
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query to upsert an Issue node."""
    query = """
    MERGE (i:Issue {id: $id})
    SET i.number = $number,
        i.title = $title,
        i.body = $body,
        i.priority = $priority,
        i.state = $state,
        i.labels = $labels
    RETURN i
    """
    return query.strip(), {
        "id": issue_id,
        "number": number,
        "title": title,
        "body": body or "",
        "priority": priority,
        "state": state,
        "labels": labels,
    }


def link_issue_references(
    issue_id: str,
    file_path: str,
    context: str = "mentioned",
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query linking an Issue node to a referenced File node."""
    normalized = file_path.replace("\\", "/").lstrip("./")
    query = """
    MERGE (i:Issue {id: $issue_id})
    MERGE (f:File {path: $file_path})
    MERGE (i)-[r:REFERENCES]->(f)
    SET r.context = $context
    RETURN r
    """
    return query.strip(), {
        "issue_id": issue_id,
        "file_path": normalized,
        "context": context,
    }


def link_member_of(
    person_handle: str,
    team_name: str,
    role: str = "member",
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query linking a Person to a Team via MEMBER_OF."""
    query = """
    MERGE (p:Person {github_handle: $person_handle})
    MERGE (t:Team {name: $team_name})
    SET p.team = CASE WHEN coalesce(p.team, '') = '' THEN $team_name ELSE p.team END
    MERGE (p)-[r:MEMBER_OF]->(t)
    SET r.role = $role
    RETURN r
    """
    return query.strip(), {
        "person_handle": person_handle,
        "team_name": team_name,
        "role": role,
    }


def link_team_owns(
    team_name: str,
    path_pattern: str,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query linking a Team to a File glob/path via OWNS."""
    normalized = path_pattern.replace("\\", "/").lstrip("/")
    query = """
    MERGE (t:Team {name: $team_name})
    MERGE (f:File {path: $path_pattern})
    SET f.language = coalesce(f.language, 'pattern'),
        f.is_test = coalesce(f.is_test, false)
    MERGE (t)-[r:OWNS]->(f)
    SET r.pattern = $path_pattern
    RETURN r
    """
    return query.strip(), {"team_name": team_name, "path_pattern": normalized}


def find_code_impact(
    start_file: str,
    max_depth: int = 3,
) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query returning files reachable via CALLS/IMPORTS/strong CO_CHANGED_WITH."""
    depth = max(1, min(int(max_depth), 10))
    normalized = start_file.replace("\\", "/").lstrip("./")
    query = f"""
    MATCH (start:File {{path: $start_file}})
    OPTIONAL MATCH p = (start)-[:CALLS|IMPORTS|CO_CHANGED_WITH*1..{depth}]-(impacted:File)
    WHERE p IS NULL
       OR all(rel IN relationships(p) WHERE type(rel) <> 'CO_CHANGED_WITH' OR coalesce(rel.weight, 0) >= 3)
    WITH DISTINCT start, impacted
    LIMIT 500
    WITH start, collect(DISTINCT impacted.path) AS neighbor_paths
    WITH start, [start.path] + [fp IN neighbor_paths WHERE fp IS NOT NULL AND fp <> start.path] AS all_files
    OPTIONAL MATCH (fn:Function)
    WHERE fn.file_path IN all_files
    RETURN start.path AS start_file,
           all_files AS affected_files,
           collect(DISTINCT fn.name) AS affected_functions
    """
    return query.strip(), {"start_file": normalized}


def find_experts_for_files(file_paths: list[str]) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query ranking people by aggregated expertise across files."""
    normalized = [p.replace("\\", "/").lstrip("./") for p in file_paths]
    query = """
    MATCH (p:Person)-[e:EXPERTISE_IN]->(f:File)
    WHERE f.path IN $file_paths
    WITH p,
         sum(coalesce(e.score, 0.0)) AS expertise_score,
         sum(CASE WHEN e.source = 'authorship' THEN coalesce(e.count, 1) ELSE 0 END) AS blame_count,
         sum(CASE WHEN e.source = 'review' THEN coalesce(e.count, 1) ELSE 0 END) AS review_count,
         sum(CASE WHEN e.source = 'incident' THEN coalesce(e.count, 1) ELSE 0 END) AS incident_count
    OPTIONAL MATCH (p)-[a:AUTHORED]->(af:File)
    WHERE af.path IN $file_paths
    WITH p, expertise_score, blame_count, review_count, incident_count,
         sum(coalesce(a.commit_count, 0)) AS authored_commits
    OPTIONAL MATCH (p)-[:MEMBER_OF]->(t:Team)
    OPTIONAL MATCH (t)-[o:OWNS]->(owned:File)
    WHERE owned.path IN $file_paths
       OR any(fp IN $file_paths WHERE fp STARTS WITH replace(owned.path, '*', ''))
    WITH p, expertise_score,
         CASE WHEN authored_commits > blame_count THEN authored_commits ELSE blame_count END AS authorship_count,
         review_count,
         incident_count,
         collect(DISTINCT t.name) AS teams,
         count(DISTINCT o) > 0 AS is_on_owning_team
    RETURN p.github_handle AS github_handle,
           coalesce(p.email, '') AS email,
           CASE
               WHEN coalesce(p.team, '') <> '' THEN p.team
               ELSE coalesce(head(teams), '')
           END AS team,
           coalesce(p.availability_status, 'available') AS availability_status,
           expertise_score,
           authorship_count,
           review_count,
           incident_count,
           is_on_owning_team
    ORDER BY expertise_score DESC, authorship_count DESC, review_count DESC
    """
    return query.strip(), {"file_paths": normalized}


def find_team_load(file_paths: list[str]) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query returning owning/involved teams and open P1 issue counts."""
    normalized = [p.replace("\\", "/").lstrip("./") for p in file_paths]
    query = """
    MATCH (t:Team)
    OPTIONAL MATCH (t)-[o:OWNS]->(owned:File)
    WHERE owned.path IN $file_paths
       OR any(fp IN $file_paths WHERE fp STARTS WITH replace(owned.path, '*', ''))
    WITH t, count(DISTINCT o) AS own_hits
    OPTIONAL MATCH (member:Person)-[:MEMBER_OF]->(t)
    WITH t, own_hits, count(DISTINCT member) AS member_count
    OPTIONAL MATCH (contrib:Person)-[:MEMBER_OF]->(t)
    OPTIONAL MATCH (contrib)-[rel:AUTHORED|EXPERTISE_IN]->(cf:File)
    WHERE cf.path IN $file_paths
    WITH t, own_hits, member_count, count(DISTINCT rel) AS contrib_hits
    WHERE own_hits > 0 OR contrib_hits > 0
    OPTIONAL MATCH (t)-[:OWNS]->(tf:File)<-[:REFERENCES]-(i:Issue)
    WHERE i.state = 'open' AND (i.priority = 'P1' OR 'P1' IN coalesce(i.labels, []))
    WITH t, member_count, count(DISTINCT i) AS linked_p1
    RETURN t.name AS team_name,
           CASE WHEN linked_p1 > coalesce(t.open_p1_count, 0) THEN linked_p1 ELSE coalesce(t.open_p1_count, 0) END AS open_p1_count,
           coalesce(t.on_call, '') AS on_call,
           member_count
    ORDER BY open_p1_count DESC, team_name ASC
    """
    return query.strip(), {"file_paths": normalized}


def find_team_load_by_name(team_name: str) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query fetching load and open P1 count for a named team."""
    query = """
    MATCH (t:Team {name: $team_name})
    OPTIONAL MATCH (m:Person)-[:MEMBER_OF]->(t)
    OPTIONAL MATCH (t)-[:OWNS]->(tf:File)<-[:REFERENCES]-(i:Issue)
    WHERE i.state = 'open' AND (i.priority = 'P1' OR 'P1' IN coalesce(i.labels, []))
    WITH t, count(DISTINCT m) AS member_count, count(DISTINCT i) AS linked_p1
    RETURN t.name AS team_name,
           CASE WHEN linked_p1 > coalesce(t.open_p1_count, 0) THEN linked_p1 ELSE coalesce(t.open_p1_count, 0) END AS open_p1_count,
           coalesce(t.on_call, '') AS on_call,
           member_count
    """
    return query.strip(), {"team_name": team_name}


def find_business_processes(file_paths: list[str]) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query returning BusinessProcess nodes linked via POWERS/REFERENCES."""
    normalized = [p.replace("\\", "/").lstrip("./") for p in file_paths]
    query = """
    MATCH (bp:BusinessProcess)
    OPTIONAL MATCH (bp)-[:POWERS|REFERENCES]-(f:File)
    WHERE f.path IN $file_paths
    OPTIONAL MATCH (bp)-[:POWERS|REFERENCES]-(i:Issue)-[:REFERENCES]->(f2:File)
    WHERE f2.path IN $file_paths
    WITH bp, collect(DISTINCT f.path) + collect(DISTINCT f2.path) AS linked_files
    WHERE size(linked_files) > 0
    RETURN bp.name AS name,
           coalesce(bp.criticality, 'MEDIUM') AS criticality,
           coalesce(bp.description, '') AS description,
           coalesce(bp.owner_team, '') AS owner_team,
           linked_files
    ORDER BY bp.name ASC
    """
    return query.strip(), {"file_paths": normalized}


def find_issues_for_files(file_paths: list[str]) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query fetching Issue metadata linked to affected files."""
    normalized = [p.replace("\\", "/").lstrip("./") for p in file_paths]
    query = """
    MATCH (i:Issue)-[:REFERENCES]->(f:File)
    WHERE f.path IN $file_paths
    RETURN DISTINCT i.id AS id,
           coalesce(i.number, 0) AS number,
           coalesce(i.title, '') AS title,
           coalesce(i.priority, '') AS priority,
           coalesce(i.state, 'open') AS state,
           coalesce(i.labels, []) AS labels,
           f.path AS file_path
    LIMIT 50
    """
    return query.strip(), {"file_paths": normalized}


def find_prs_for_files(file_paths: list[str]) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query fetching recent PR titles/bodies touching affected files."""
    normalized = [p.replace("\\", "/").lstrip("./") for p in file_paths]
    query = """
    MATCH (pr:PR)-[:MODIFIES]->(f:File)
    WHERE f.path IN $file_paths
    RETURN DISTINCT pr.number AS number,
           coalesce(pr.title, '') AS title,
           coalesce(pr.body, '') AS body,
           coalesce(pr.state, '') AS state,
           coalesce(pr.author, '') AS author,
           f.path AS file_path
    LIMIT 25
    """
    return query.strip(), {"file_paths": normalized}


def resolve_target_file(tokens: list[str]) -> tuple[str, dict[str, Any]]:
    """Return a Cypher query matching tokens against File.path, Class.name, or Function.name."""
    query = """
    OPTIONAL MATCH (f:File)
    WHERE any(tok IN $tokens WHERE toLower(f.path) CONTAINS toLower(tok))
    WITH collect(DISTINCT {file_path: f.path, symbol: null, score: 2}) AS file_hits
    OPTIONAL MATCH (c:Class)
    WHERE any(tok IN $tokens WHERE toLower(c.name) CONTAINS toLower(tok))
    WITH file_hits, collect(DISTINCT {file_path: c.file_path, symbol: c.name, score: 3}) AS class_hits
    OPTIONAL MATCH (fn:Function)
    WHERE any(tok IN $tokens WHERE toLower(fn.name) CONTAINS toLower(tok))
    WITH file_hits + class_hits + collect(DISTINCT {file_path: fn.file_path, symbol: fn.name, score: 1}) AS all_hits
    UNWIND all_hits AS hit
    WITH hit
    WHERE hit.file_path IS NOT NULL
    RETURN hit.file_path AS file_path, hit.symbol AS symbol, hit.score AS score
    ORDER BY hit.score DESC, hit.file_path ASC
    LIMIT 5
    """
    return query.strip(), {"tokens": tokens}
