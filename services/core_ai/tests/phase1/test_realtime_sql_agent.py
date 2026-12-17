from __future__ import annotations

import json

import pytest

from app.services.tools.enterprise_tools import (
    EnterpriseToolExecution,
    _serialize_structured_within_cap,
    format_enterprise_snapshot,
)
from app.services.tools.realtime_sql_agent import (
    build_realtime_sql_function_declarations,
    build_realtime_sql_schema_guide,
    execute_realtime_sql_tool,
    get_allowed_databases_for_role,
    validate_realtime_sql,
)


@pytest.mark.parametrize(
    ("db", "sql", "role"),
    [
        ("sfa", "DELETE FROM \"order\" WHERE order_id = '1'", "ceo"),
        ("sfa", "UPDATE \"order\" SET status = 'CANCELLED'", "ceo"),
        ("sfa", "INSERT INTO sale_team(sale_team_name) VALUES ('hack')", "ceo"),
        ("sfa", "DROP TABLE \"order\"", "ceo"),
        ("sfa", "SELECT 1 FROM sale_team; DROP TABLE sale_team", "ceo"),
        ("sfa", "SELECT * FROM sale_team -- bypass", "ceo"),
        ("sfa", "SELECT * FROM sale_team /* comment */", "ceo"),
        ("sfa", "SELECT pg_sleep(10) FROM sale_team", "ceo"),
        ("sfa", "SELECT pg_read_file('/etc/passwd') FROM sale_team", "ceo"),
        ("sfa", "SELECT * INTO temp_tbl FROM sale_team", "ceo"),
        ("core", "SELECT * FROM users LIMIT 5", "ceo"),
        ("core", "SELECT user_id, password_hash FROM users LIMIT 5", "ceo"),
        ("core", "SELECT user_id, two_factor_secret FROM users LIMIT 5", "ceo"),
        ("wms", "SELECT sku, imported_price FROM product LIMIT 5", "sales"),
        ("wms", "SELECT sku, imported_price FROM product LIMIT 5", "operations"),
        ("office", "SELECT * FROM expense_requests LIMIT 5", "sales"),
        ("office", "SELECT * FROM cash_accounts LIMIT 5", "hr"),
        ("sfa", "SELECT * FROM sale_team LIMIT 5", "hr"),
        ("sfa", "SELECT * FROM sale_team LIMIT 5", "intern"),
        ("oms", "SELECT * FROM ecom_orders LIMIT 5", "operations"),
    ],
)
def test_validate_realtime_sql_blocks_mutations_injections_and_rbac_violations(
    db: str,
    sql: str,
    role: str,
):
    res = validate_realtime_sql(database=db, sql=sql, effective_role=role)  # type: ignore[arg-type]
    assert res.ok is False, f"Expected SQL to be blocked for {role}/{db}: {sql}"


def test_validate_realtime_sql_allows_safe_cte_selects_and_rbac_tables():
    # CEO complex CTE comparing SFA team discounts
    cte_sql = """
    WITH team_disc AS (
        SELECT st.sale_team_name,
               COUNT(DISTINCT o.order_id) AS orders,
               SUM(COALESCE(od.line_item_discount_amount, 0)) AS disc_vnd
        FROM "order" o
        INNER JOIN working_team wt ON wt.working_team_id = o.working_team_id
        INNER JOIN sale_team st ON st.sale_team_id = wt.sale_team_id
        LEFT JOIN order_detail od ON od.order_id = o.order_id
        WHERE o.status <> 'CANCELLED'
        GROUP BY 1
    )
    SELECT sale_team_name, orders, disc_vnd FROM team_disc ORDER BY disc_vnd DESC LIMIT 10;
    """
    r1 = validate_realtime_sql(database="sfa", sql=cte_sql, effective_role="ceo")
    assert r1.ok is True
    assert not r1.cleaned_sql.endswith(";")

    # Core user name lookup with explicit safe columns
    r2 = validate_realtime_sql(
        database="core",
        sql="SELECT user_id::text, name FROM users WHERE role = 'sales' LIMIT 20",
        effective_role="sales",
    )
    assert r2.ok is True

    # CEO/finance CAN read WMS imported_price
    r3 = validate_realtime_sql(
        database="wms",
        sql="SELECT sku, price, imported_price FROM product LIMIT 10",
        effective_role="finance",
    )
    assert r3.ok is True

    # Operations CAN read OMS stocks but NOT ecom_orders
    r4 = validate_realtime_sql(
        database="oms",
        sql="SELECT product_code, qty FROM stocks LIMIT 10",
        effective_role="operations",
    )
    assert r4.ok is True

    # Intern gets zero databases & zero function declarations
    assert get_allowed_databases_for_role("intern") == []
    assert build_realtime_sql_function_declarations("intern") == []
    assert build_realtime_sql_schema_guide("intern") == ""


@pytest.mark.asyncio
async def test_execute_realtime_sql_tool_sanitizes_output_and_caps_rows():
    class FakeDbs:
        def is_configured(self, name: str) -> bool:
            return name in {"sfa", "core"}

        async def query_rows(self, source: str, sql: str, params=None):
            if "information_schema.columns" in sql:
                return [
                    {"column_name": "user_id", "data_type": "uuid"},
                    {"column_name": "name", "data_type": "text"},
                    {"column_name": "password_hash", "data_type": "text"},
                ]
            return [
                {"user_id": f"u-{i}", "name": f"User {i}", "password_hash": "SECRET"}
                for i in range(130)
            ]

    # Schema inspection strips secret columns automatically
    schema_res = await execute_realtime_sql_tool(
        tool_name="inspect_db_schema",
        args={"database": "core", "table_name": "users"},
        dbs=FakeDbs(),  # type: ignore[arg-type]
        effective_role="ceo",
    )
    assert schema_res["ok"] is True
    col_names = [c["column"] for c in schema_res["columns"]]
    assert col_names == ["user_id", "name"]
    assert "password_hash" not in col_names

    # Query execution caps at 120 rows & strips sensitive keys defensively
    q_res = await execute_realtime_sql_tool(
        tool_name="query_realtime_db",
        args={
            "database": "core",
            "sql": "SELECT user_id::text, name FROM users",
            "purpose": "Lấy tên nhân sự",
        },
        dbs=FakeDbs(),  # type: ignore[arg-type]
        effective_role="ceo",
    )
    assert q_res["ok"] is True
    assert q_res["row_count"] == 120
    assert q_res["has_more_rows"] is True
    assert all("password_hash" not in r for r in q_res["rows"])


def test_structured_serializer_never_emits_broken_truncated_json():
    huge_payload = {
        "summary": {"total": 500},
        "items": [{"id": f"SF-PIC-{i:04d}", "name": "Khách hàng B2B " * 5} for i in range(400)],
    }
    compact = _serialize_structured_within_cap(huge_payload, 4_000)
    assert "...(truncated)" not in compact
    assert len(compact) <= 4_000
    parsed = json.loads(compact)  # MUST be 100% valid JSON!
    assert parsed["summary"] == {"total": 500}
    assert isinstance(parsed["items"], list) and len(parsed["items"]) >= 3

    snap = format_enterprise_snapshot(
        [
            EnterpriseToolExecution(
                tool_name="sfa_b2b_sales",
                source_db="sfa",
                label="SFA",
                status="success",
                latency_ms=22,
                data={"teams": [{"leader": "Thu Cúc"}, {"leader": "Lê Diễm"}, {"leader": "Thanh Thuý"}]},
                summary="3 teams",
                cache_status="live",
            )
        ]
    )
    assert "...(truncated)" not in snap
    assert "Lê Diễm" in snap
    assert "Thanh Thuý" in snap
