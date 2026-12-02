"""Comparison Agent: market questions answered with read-only SQL over cc.v_card_compare.

The LLM writes the SQL; validate_sql() is the guard (sqlglot AST, not regex): one SELECT statement, only
whitelisted views, no dangerous functions, forced LIMIT. The connection itself is also read-only (role chat_ro)."""
from __future__ import annotations

import sqlite3
from typing import Callable, Protocol

import sqlglot
from sqlglot import exp

ALLOWED_RELATIONS = {"v_card_compare", "v_card_latest", "v_field_coverage", "v_card_regulations"}
BLOCKED_FUNCS = {"pg_sleep", "pg_read_file", "pg_ls_dir", "lo_import", "lo_export", "dblink", "set_config", "current_setting",
                 "pg_read_binary_file", "pg_terminate_backend", "load_extension", "readfile"}
MAX_ROWS = 50


class SqlRejected(ValueError):
    pass


def validate_sql(sql: str, dialect: str = "postgres") -> str:
    try:
        trees = sqlglot.parse(sql.strip().rstrip(";"), read=dialect)
    except sqlglot.errors.ParseError as e:
        raise SqlRejected(f"cannot parse SQL: {e}") from e
    if len(trees) != 1 or trees[0] is None:
        raise SqlRejected("exactly one statement is allowed")
    tree = trees[0]
    if not isinstance(tree, (exp.Select, exp.Union)):
        raise SqlRejected("only SELECT statements are allowed")
    forbidden = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter, exp.Command, exp.Into, exp.Copy)
    if any(tree.find(t) for t in forbidden):
        raise SqlRejected("statement contains a write or DDL operation")
    cte_names = {c.alias_or_name for c in tree.find_all(exp.CTE)}
    for t in tree.find_all(exp.Table):
        if t.name in cte_names:
            continue
        if t.name.lower() not in ALLOWED_RELATIONS or (t.db and t.db.lower() != "cc"):
            raise SqlRejected(f"relation not allowed: {t.sql()}")
    for f in tree.find_all(exp.Func):
        name = (f.sql_name() if hasattr(f, "sql_name") else type(f).__name__).lower()
        if name in BLOCKED_FUNCS or (isinstance(f, exp.Anonymous) and f.name.lower() in BLOCKED_FUNCS):
            raise SqlRejected(f"function not allowed: {name}")
    limit = tree.args.get("limit")
    try:
        cur = int(limit.expression.name) if limit is not None else None
    except (ValueError, AttributeError):
        cur = None
    if cur is None or cur > MAX_ROWS:
        tree = tree.limit(MAX_ROWS)
    return tree.sql(dialect=dialect)


class SqlExecutor(Protocol):
    dialect: str
    def run(self, sql: str) -> tuple[list[str], list[tuple]]: ...


class PgReadOnlyExecutor:
    dialect = "postgres"

    def __init__(self, dsn_ro: str):
        import psycopg
        self._conn = psycopg.connect(dsn_ro, autocommit=True, options="-c default_transaction_read_only=on -c statement_timeout=3000")

    def run(self, sql: str):
        with self._conn.cursor() as cur:
            cur.execute(sql)
            return [d.name for d in cur.description], cur.fetchall()


class SqliteExecutor:
    """Offline stand-in: loads the flat card rows into an in-memory SQLite table named v_card_compare."""
    dialect = "sqlite"

    def __init__(self, rows: list[dict]):
        self._db = sqlite3.connect(":memory:", check_same_thread=False)
        cols = list(rows[0])
        self._db.execute(f"CREATE TABLE v_card_compare ({', '.join(cols)})")
        self._db.executemany(f"INSERT INTO v_card_compare VALUES ({','.join('?' * len(cols))})",
                             [tuple(int(v) if isinstance(v, bool) else v for v in r.values()) for r in rows])

    def run(self, sql: str):
        cur = self._db.execute(sql)
        return [d[0] for d in cur.description], cur.fetchall()


def run_comparison(question: str, write_sql: Callable[[str], str], executor: SqlExecutor) -> tuple[str, str, str]:
    """Returns (validated_sql, markdown_table, note). Raises SqlRejected on an unsafe query."""
    raw = write_sql(question)
    sql = validate_sql(raw, "postgres")                          # LLM writes Postgres; validate in that dialect
    if executor.dialect != "postgres":
        tree = sqlglot.parse_one(sql, read="postgres")
        for t in tree.find_all(exp.Table):
            t.set("db", None)                                   # SQLite has no 'cc.' schema
        sql = tree.sql(dialect=executor.dialect)
    cols, rows = executor.run(sql)
    if not rows:
        return sql, "(no rows)", "The query returned no rows."
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join("" if v is None else str(v) for v in r) + " |" for r in rows]
    return sql, "\n".join(lines), f"{len(rows)} row(s) from the {len(rows)}-card-or-fewer result."
