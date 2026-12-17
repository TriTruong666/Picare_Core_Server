"""Realtime Read-Only PostgreSQL Query Agent for Picare Core AI.

Gives Gemini native Function Calling (`query_realtime_db`, `inspect_db_schema`)
to run arbitrary live read-only SQL queries directly against Picare's 5 PostgreSQL
databases (`sfa`, `oms`, `wms`, `office`, `core`) whenever structured pre-fetch
data doesn't cover an ad-hoc question, filter, date range, or cross-check.

Security Architecture (5-Layer Defense-in-Depth):
1. PostgreSQL session-level `default_transaction_read_only = on` + `statement_timeout`.
2. Strict single-statement `SELECT` / `WITH ... SELECT` AST/token validator (blocks
   stacked `;`, comments, DML/DDL, admin functions like `pg_read_file` / `pg_sleep`).
3. Role-based database & table allowlist (`ROLE_DB_TABLE_ALLOWLIST`) — `intern` is
   completely blocked; non-finance roles cannot read Office budgets/cash/cost prices.
4. Sensitive column blocker (rejects SQL referencing passwords/tokens/secrets/hashes/
   2FA/OTP/salaries AND redacts any matching output key defensively).
5. Hard row limit (`MAX_RESULT_ROWS = 120`) + serialized char cap (`36_000`) with valid
   structured JSON (never mid-JSON string slicing).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any

from app.core.auth import CanonicalRole
from app.core.external_dbs import ExternalDbRegistry, ExternalDbUnavailableError
from app.core.telemetry import get_logger

logger = get_logger("core_ai.tools.realtime_sql_agent")

MAX_RESULT_ROWS = 120
MAX_RESULT_JSON_CHARS = 36_000
MAX_SQL_LENGTH = 4_000

VALID_DBS: frozenset[str] = frozenset({"sfa", "oms", "wms", "office", "core"})

# Forbidden SQL keywords / PostgreSQL system functions (word-boundary matched outside strings)
_FORBIDDEN_SQL_TOKENS: tuple[str, ...] = (
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "truncate",
    "create",
    "replace",
    "merge",
    "grant",
    "revoke",
    "copy",
    "execute",
    "exec",
    "call",
    "do",
    "set",
    "reset",
    "vacuum",
    "analyze",
    "cluster",
    "lock",
    "listen",
    "notify",
    "prepare",
    "deallocate",
    "discard",
    "checkpoint",
    "reindex",
    "refresh",
    "comment",
    "security",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
    "pg_sleep",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "pg_reload_conf",
    "pg_rotate_logfile",
    "lo_import",
    "lo_export",
    "lo_unlink",
    "dblink",
    "dblink_exec",
    "dblink_connect",
)

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(?:" + "|".join(_FORBIDDEN_SQL_TOKENS) + r")\b",
    re.IGNORECASE,
)

# Sensitive column / credential markers strictly blocked for ALL roles (including CEO)
_ALWAYS_BLOCKED_COLUMNS_RE = re.compile(
    r"\b(?:password\w*|passwd\w*|pwd_hash|salt|secret\w*|refresh_token\w*|access_token\w*|"
    r"token_hash|api_key\w*|private_key\w*|two_factor\w*|totp\w*|otp_code\w*|backup_codes?|"
    r"session_token\w*|mfa_\w*)\b",
    re.IGNORECASE,
)

# Finance-restricted valuation / cost columns blocked for non-finance roles
_NON_FINANCE_BLOCKED_COLUMNS_RE = re.compile(
    r"\b(?:imported_price|cost_price|unit_cost|cogs|base_salary|salary\w*)\b",
    re.IGNORECASE,
)

_SENSITIVE_OUTPUT_KEY_MARKERS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "hash",
    "salt",
    "two_factor",
    "totp",
    "otp",
    "private_key",
    "api_key",
)

# Allowed tables per (role, database)
_FULL_SFA_TABLES: frozenset[str] = frozenset(
    {
        "order",
        "order_detail",
        "order_detail_stock_allocation",
        "order_cluster",
        "order_history",
        "order_return",
        "order_return_detail",
        "sale_tracking",
        "sale_tracking_detail",
        "sale_tracking_event",
        "sale_team",
        "sale_team_member",
        "working_team",
        "working_team_support_member",
        "sale_brand",
        "sale_brand_detail",
        "payment",
        "payment_source",
        "payment_transaction",
        "customer",
        "customer_delivery_address",
        "customer_purchase",
        "customer_purchase_summary",
        "promotions",
        "distribution_product",
        "companies",
        "ebiz_customer_group",
        "ebiz_employee_mappings",
    }
)

_OPS_SFA_TABLES: frozenset[str] = frozenset(
    {
        "order",
        "order_detail",
        "order_cluster",
        "order_return",
        "order_return_detail",
        "sale_team",
        "working_team",
        "companies",
    }
)

_FULL_OMS_TABLES: frozenset[str] = frozenset(
    {
        "ecom_orders",
        "ecom_order_details",
        "stocks",
        "misa_stock",
        "misa_combos",
        "sku_alias_mapping",
        "shops",
        "companies",
        "products",
        "order_items",
    }
)

_OPS_OMS_TABLES: frozenset[str] = frozenset(
    {
        "stocks",
        "misa_stock",
        "misa_combos",
        "sku_alias_mapping",
        "products",
    }
)

_FULL_WMS_TABLES: frozenset[str] = frozenset(
    {
        "stock",
        "product",
        "brand",
        "warehouse",
        "shipping_order",
        "shipping_order_item",
        "delivery_session",
        "delivery_session_order",
        "warehouse_transfer",
        "warehouse_transfer_item",
        "stock_reservation",
        "inbound_order",
        "inbound_order_item",
        "outbound_order",
        "outbound_order_item",
        "stock_movement",
        "companies",
    }
)

_OFFICE_ORG_TABLES: frozenset[str] = frozenset(
    {
        "departments",
        "members",
        "approvals",
        "tasks",
        "meetings",
        "leave_requests",
    }
)

_OFFICE_FINANCE_TABLES: frozenset[str] = frozenset(
    {
        *_OFFICE_ORG_TABLES,
        "budgets",
        "budget_plans",
        "budget_items",
        "expense_requests",
        "cash_accounts",
        "cash_transactions",
        "revenues",
        "revenue_records",
        "financial_variances",
        "sfa_reconciliations",
        "oms_reconciliations",
    }
)

_CORE_PUBLIC_TABLES: frozenset[str] = frozenset({"users"})


def get_allowed_tables_for_role(
    effective_role: CanonicalRole,
    database: str,
) -> frozenset[str]:
    """Return allowed table names for `(effective_role, database)`. Empty set = denied."""
    db = (database or "").strip().lower()
    if db not in VALID_DBS or effective_role == "intern":
        return frozenset()

    if effective_role in {"ceo", "admin", "finance"}:
        return {
            "sfa": _FULL_SFA_TABLES,
            "oms": _FULL_OMS_TABLES,
            "wms": _FULL_WMS_TABLES,
            "office": _OFFICE_FINANCE_TABLES,
            "core": _CORE_PUBLIC_TABLES,
        }[db]

    if effective_role in {"sales", "marketing_ecom"}:
        return {
            "sfa": _FULL_SFA_TABLES,
            "oms": _FULL_OMS_TABLES,
            "wms": _FULL_WMS_TABLES,
            "office": frozenset({"departments", "members"}),
            "core": _CORE_PUBLIC_TABLES,
        }[db]

    if effective_role == "operations":
        return {
            "sfa": _OPS_SFA_TABLES,
            "oms": _OPS_OMS_TABLES,
            "wms": _FULL_WMS_TABLES,
            "office": frozenset({"departments", "members"}),
            "core": _CORE_PUBLIC_TABLES,
        }[db]

    if effective_role == "hr":
        return {
            "office": _OFFICE_ORG_TABLES,
            "core": _CORE_PUBLIC_TABLES,
        }.get(db, frozenset())

    return frozenset()


def get_allowed_databases_for_role(effective_role: CanonicalRole) -> list[str]:
    return [db for db in ("sfa", "oms", "wms", "office", "core") if get_allowed_tables_for_role(effective_role, db)]


def _strip_sql_string_literals(sql: str) -> str:
    """Replace single-quoted SQL string literals with empty quotes so keyword checks inspect only SQL syntax."""
    return re.sub(r"'(?:''|[^'])*'", "''", sql)


def _extract_referenced_tables(sql_without_strings: str) -> set[str]:
    """Extract table identifiers after FROM / JOIN (excluding CTE names defined in WITH clauses)."""
    # Collect CTE names defined via WITH <name> AS ( or , <name> AS (
    cte_names = {
        m.group(1).strip('"').lower()
        for m in re.finditer(
            r"(?:\bWITH\b|,)\s*(?:RECURSIVE\s+)?(\"?[a-zA-Z_][a-zA-Z0-9_]*\"?)\s*(?:\([^)]*\))?\s+AS\s*\(",
            sql_without_strings,
            re.IGNORECASE,
        )
    }
    tables: set[str] = set()
    for m in re.finditer(
        r"\b(?:FROM|JOIN)\s+(?:([a-zA-Z_][a-zA-Z0-9_]*)\.)?(\"?[a-zA-Z_][a-zA-Z0-9_]*\"?)",
        sql_without_strings,
        re.IGNORECASE,
    ):
        schema = (m.group(1) or "").strip('"').lower()
        tbl = m.group(2).strip('"').lower()
        # Skip subqueries `FROM (` (won't match identifier) and PostgreSQL set-returning funcs like unnest/jsonb_array_elements
        if tbl in {
            "unnest",
            "generate_series",
            "jsonb_array_elements",
            "jsonb_array_elements_text",
            "jsonb_each",
            "jsonb_each_text",
            "lateral",
            "values",
        }:
            continue
        if schema in {"pg_catalog", "information_schema"}:
            tables.add(f"{schema}.{tbl}")
            continue
        if tbl in cte_names:
            continue
        tables.add(tbl)
    return tables


@dataclass(frozen=True)
class SqlValidationResult:
    ok: bool
    cleaned_sql: str = ""
    error: str = ""


def validate_realtime_sql(
    *,
    database: str,
    sql: str,
    effective_role: CanonicalRole,
) -> SqlValidationResult:
    """Strictly validate a read-only SQL query against RBAC, syntax, and table/column rules."""
    db = (database or "").strip().lower()
    if db not in VALID_DBS:
        return SqlValidationResult(
            ok=False,
            error=f"Database '{database}' không hợp lệ. Chỉ chấp nhận: sfa, oms, wms, office, core.",
        )

    allowed_tables = get_allowed_tables_for_role(effective_role, db)
    if not allowed_tables:
        return SqlValidationResult(
            ok=False,
            error=f"Vai trò '{effective_role}' không có quyền truy vấn trực tiếp database '{db}'.",
        )

    raw = (sql or "").strip()
    if not raw:
        return SqlValidationResult(ok=False, error="Câu lệnh SQL trống.")
    if len(raw) > MAX_SQL_LENGTH:
        return SqlValidationResult(
            ok=False, error=f"Câu lệnh SQL vượt quá giới hạn {MAX_SQL_LENGTH} ký tự."
        )

    # Strip a single optional trailing semicolon
    cleaned = raw.rstrip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()

    # Reject SQL comments (prevents comment-smuggled attacks)
    no_strings = _strip_sql_string_literals(cleaned)
    if "--" in no_strings or "/*" in no_strings or "*/" in no_strings:
        return SqlValidationResult(
            ok=False, error="Không cho phép comment (`--` hoặc `/* */`) trong SQL realtime."
        )

    # Reject stacked multi-statement semicolons
    if ";" in no_strings:
        return SqlValidationResult(
            ok=False, error="Chỉ cho phép chạy đúng 1 câu lệnh SELECT duy nhất (cấm nhiều câu lệnh)."
        )

    # Must begin with SELECT or WITH
    first_word_m = re.match(r"^\s*([a-zA-Z]+)\b", no_strings)
    if not first_word_m or first_word_m.group(1).lower() not in {"select", "with"}:
        return SqlValidationResult(
            ok=False, error="Chỉ chấp nhận câu lệnh đọc bắt đầu bằng SELECT hoặc WITH."
        )

    # Reject any DML/DDL/admin keyword
    forb = _FORBIDDEN_SQL_RE.search(no_strings)
    if forb:
        return SqlValidationResult(
            ok=False,
            error=f"Từ khóa '{forb.group(0)}' bị cấm trong chế độ đọc realtime (read-only).",
        )

    # Reject SELECT INTO
    if re.search(r"\bSELECT\b.+\bINTO\b", no_strings, re.IGNORECASE | re.DOTALL):
        return SqlValidationResult(ok=False, error="Không cho phép SELECT INTO trong chế độ đọc.")

    # Reject sensitive credential columns for ALL roles
    sens = _ALWAYS_BLOCKED_COLUMNS_RE.search(no_strings)
    if sens:
        return SqlValidationResult(
            ok=False,
            error=f"Cột bảo mật '{sens.group(0)}' bị chặn truy xuất ở mọi phân quyền.",
        )

    # Reject cost/salary columns for non-finance roles
    if effective_role not in {"ceo", "admin", "finance"}:
        fin_col = _NON_FINANCE_BLOCKED_COLUMNS_RE.search(no_strings)
        if fin_col:
            return SqlValidationResult(
                ok=False,
                error=f"Vai trò '{effective_role}' không có quyền đọc cột định giá/lương '{fin_col.group(0)}'.",
            )

    # Enforce per-role table allowlist
    referenced = _extract_referenced_tables(no_strings)
    if not referenced:
        return SqlValidationResult(
            ok=False, error="Câu lệnh phải truy vấn ít nhất 1 bảng hợp lệ."
        )
    disallowed = sorted(t for t in referenced if t not in allowed_tables)
    if disallowed:
        return SqlValidationResult(
            ok=False,
            error=(
                f"Bảng {', '.join(disallowed)} không nằm trong danh sách được phép truy vấn "
                f"trên DB '{db}' với vai trò '{effective_role}'. "
                f"Các bảng hợp lệ: {', '.join(sorted(allowed_tables))}."
            ),
        )

    # Enforce SELECT * guard on core.users so password/token columns are never fetched
    if db == "core" and re.search(r"\bSELECT\s+(?:\w+\.)?\*", no_strings, re.IGNORECASE):
        return SqlValidationResult(
            ok=False,
            error="Trên DB 'core' bắt buộc chỉ định rõ cột (ví dụ: SELECT user_id::text, name, email, role FROM users), không dùng SELECT *.",
        )

    return SqlValidationResult(ok=True, cleaned_sql=cleaned)


def _sanitize_output_rows(
    rows: list[dict[str, Any]],
    *,
    effective_role: CanonicalRole,
) -> list[dict[str, Any]]:
    """Defensively strip any sensitive credential/valuation keys from returned rows."""
    allow_valuation = effective_role in {"ceo", "admin", "finance"}
    sanitized: list[dict[str, Any]] = []
    for row in rows:
        clean_row: dict[str, Any] = {}
        for k, v in row.items():
            kl = str(k).lower()
            if any(marker in kl for marker in _SENSITIVE_OUTPUT_KEY_MARKERS):
                continue
            if not allow_valuation and kl in {"imported_price", "cost_price", "unit_cost", "cogs", "salary", "base_salary"}:
                continue
            clean_row[str(k)] = v
        sanitized.append(clean_row)
    return sanitized


def build_realtime_sql_function_declarations(
    effective_role: CanonicalRole,
) -> list[dict[str, Any]]:
    """Return Gemini FunctionDeclaration specs for live read-only PostgreSQL querying."""
    allowed_dbs = get_allowed_databases_for_role(effective_role)
    if not allowed_dbs:
        return []

    return [
        {
            "name": "query_realtime_db",
            "description": (
                "Thực thi câu lệnh SQL PostgreSQL READ-ONLY (SELECT / WITH ... SELECT) trực tiếp "
                "lên cơ sở dữ liệu realtime của Picare để lấy số liệu chính xác 100% (không dùng snapshot cũ, "
                "không bị cắt xén). Dùng tool này bất cứ khi nào cần lọc theo tháng/ngày, tính tỷ lệ chiết khấu/"
                "khuyến mãi, tra cứu đơn hàng/khách hàng/SKU/tồn kho/vận đơn cụ thể, hoặc đối chiếu tên tài khoản "
                "chính xác từ bảng core.users(user_id, name)."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "database": {
                        "type": "STRING",
                        "enum": allowed_dbs,
                        "description": "Tên database PostgreSQL mục tiêu (sfa, oms, wms, office, core).",
                    },
                    "sql": {
                        "type": "STRING",
                        "description": (
                            "Câu lệnh PostgreSQL SELECT (hoặc WITH ... SELECT) hợp lệ, không comment, "
                            "không dấu ; ở giữa. Lưu ý bảng order trên SFA phải viết trong ngoặc kép \"order\" "
                            "và cột ngày tạo là \"createdAt\". Luôn thêm LIMIT hợp lý (<= 120)."
                        ),
                    },
                    "purpose": {
                        "type": "STRING",
                        "description": "Mô tả ngắn bằng tiếng Việt (5-12 từ) mục đích truy vấn để hiển thị cho người dùng.",
                    },
                },
                "required": ["database", "sql", "purpose"],
            },
        },
        {
            "name": "inspect_db_schema",
            "description": (
                "Tra cứu danh sách cột thực tế của một bảng trên PostgreSQL Picare khi cần xác nhận "
                "chính xác tên cột trước khi viết SQL."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "database": {
                        "type": "STRING",
                        "enum": allowed_dbs,
                        "description": "Tên database cần xem cấu trúc bảng.",
                    },
                    "table_name": {
                        "type": "STRING",
                        "description": "Tên bảng cần kiểm tra cột (ví dụ: order, order_detail, stock, ecom_orders).",
                    },
                },
                "required": ["database", "table_name"],
            },
        },
    ]


def build_realtime_sql_schema_guide(effective_role: CanonicalRole) -> str:
    """Compact verified PostgreSQL schema guide injected when realtime SQL tool is active."""
    allowed_dbs = get_allowed_databases_for_role(effective_role)
    if not allowed_dbs:
        return ""

    sections: list[str] = [
        "CÔNG CỤ TRUY VẤN DATABASE REALTIME TRỰC TIẾP (`query_realtime_db` & `inspect_db_schema`):",
        "- Bạn ĐANG KẾT NỐI TRỰC TIẾP REALTIME (read-only) tới PostgreSQL của Picare. TUYỆT ĐỐI KHÔNG BAO GIỜ xin lỗi kiểu 'snapshot bị cắt ngắn (truncated)' hay tự ước tính/bịa số liệu, bịa họ tên!",
        "- Nếu dữ liệu có sẵn phía trên đã đủ 100% và rõ ràng cho câu hỏi → trả lời thẳng ngay không cần gọi thêm SQL để nhanh nhất.",
        "- Nếu câu hỏi yêu cầu bất kỳ phép lọc, khung thời gian, so sánh, chiết khấu/CTKM, danh sách đơn/khách hàng/SKU, hoặc thông tin nào CHƯA CÓ ĐẦY ĐỦ → GỌI NGAY `query_realtime_db` trực tiếp bằng sơ đồ bảng đã xác thực bên dưới (KHÔNG cần gọi `inspect_db_schema` trước trừ khi gặp lỗi tên cột)!",
        "- Có thể gộp các điều kiện vào 1–2 câu SQL gọn (và nếu cần đối chiếu nhiều `user_id` từ `core.users`, dùng 1 câu `WHERE user_id::text IN (...)` duy nhất thay vì gọi từng ID lẻ). Tối ưu gói gọn trong 1–3 lượt gọi SQL rồi tổng hợp trả lời ngay.",
        "- LƯU Ý TÊN NHÂN SỰ/LEADER: Luôn dùng đúng nguyên văn cột `name` từ `core.users` (ví dụ `Thu Cúc`, `Lê Diễm`, `Thanh Thuý`, `Trịnh Hằng`) — TUYỆT ĐỐI KHÔNG tự bịa thêm họ đệm.",
        "",
        "SƠ ĐỒ BẢNG CHÍNH (POSTGRESQL):",
    ]

    if "sfa" in allowed_dbs:
        sections.append(
            "• DB `sfa` (B2B Saleforce — giờ VN: `AT TIME ZONE 'Asia/Ho_Chi_Minh'`):\n"
            "  - `\"order\"` (BẮT BUỘC NGOẶC KÉP): `order_id, company_id ('PIC'|'TH'|'DMC'), status ('COMPLETED'|'SHIPPED'|'SHIPPING'|'APPROVED'|'WAITING_FINANCE'|'WAITING_ADMIN'|'INDEPENDENT_SALE'|'RETURN_COMPLETED'|'CANCELLED'), working_team_id, created_by, sub_total_amount, discount_amount, order_discount_amount, total_amount, returned_amount, customer_snapshot (JSONB: 'customerName'), shipping_snapshot, cluster_id, is_long_chau, \"createdAt\"`.\n"
            "  - `order_detail`: `order_id, product_id, quantity, unit_list_price, unit_sell_price, line_item_amount, is_gift (boolean), discount_type ('NONE'|'PERCENT'|'GIFT'), discount_value, line_item_discount_amount, line_item_discount_percentage, line_net_amount, product_snapshot (JSONB: 'skuCode','productName','brandId')`.\n"
            "  - `sale_tracking`: `sale_tracking_id, order_id, sale_team_id, sale_user_id, tracking_status ('REVENUE_RECOGNIZED'), order_status, booking_date, recognized_revenue_amount, returned_amount, collected_amount`.\n"
            "  - `sale_tracking_detail`: `sale_tracking_id, brand_id, product_id, quantity, gross_amount, line_discount_amount, order_discount_allocated, commissionable_amount, commission_amount, returned_amount`.\n"
            "  - `sale_team`: `sale_team_id, sale_team_name, sale_leader_id, status`; `sale_team_member`: `sale_team_id, user_id, status`; `working_team`: `working_team_id, sale_team_id, working_team_name`.\n"
            "  - `payment_transaction`: `order_id, amount, transaction_type ('COLLECTION'), occurred_at`; `order_history`: `actor_id, actor_name, order_id, \"createdAt\"` (dùng tra tên nếu UUID không còn trong core.users); `order_return` & `order_return_detail`; `customer`; `promotions`."
        )
    if "oms" in allowed_dbs:
        sections.append(
            "• DB `oms` (TMĐT Shopee/TikTok/Haravan):\n"
            "  - `ecom_orders`: `order_id, platform, shop_name, company_code, status, sale_date, total_amount, seller_receive_amount, platform_fee`.\n"
            "  - `ecom_order_details`: `order_id, sku, product_name, qty, price`.\n"
            "  - `stocks`, `misa_stock`, `misa_combos`, `sku_alias_mapping`."
        )
    if "wms" in allowed_dbs:
        sections.append(
            "• DB `wms` (Kho vận & Giao hàng B2B):\n"
            "  - `stock`: `company_id, warehouse_code, sku_code, product_name, qty, reserved_qty, expired_date` (tồn khả dụng = `GREATEST(qty - reserved_qty, 0)`; kho không bán được: `KHO TONG DOI TRA`, `KHO TONG TIEU HUY`, `KHO SAMPLE`).\n"
            "  - `product`: `company_id, sku, product_name, brand_id, price` (+ `imported_price` chỉ cho CEO/Admin/Tài chính); `brand`: `brand_code, brand_name`; `warehouse`: `company_id, warehouse_code, sale_channel`.\n"
            "  - `shipping_order`: `shipping_order_id, company_id, source_order_id, delivery_method, carrier_code ('SELF_DELIVERY'|'VIETTEL_POST'|'247_EXPRESS'|'COACH_DELIVERY'), tracking_code, status, total_fee, cod_amount, recipient_name, created_at`; `warehouse_transfer`."
        )
    if "office" in allowed_dbs:
        fin_extra = (
            ", `budget_plans`, `expense_requests`, `cash_accounts`, `revenues`, `financial_variances`"
            if effective_role in {"ceo", "admin", "finance"}
            else ""
        )
        sections.append(
            f"• DB `office`: `departments`, `members`{fin_extra}."
        )
    if "core" in allowed_dbs:
        sections.append(
            "• DB `core`: `users` — CHỈ truy vấn `SELECT user_id::text, name, email, role FROM users WHERE ...` để đối chiếu tên thật nguyên văn từ UUID."
        )

    return "\n".join(sections)


async def execute_realtime_sql_tool(
    *,
    tool_name: str,
    args: dict[str, Any],
    dbs: ExternalDbRegistry,
    effective_role: CanonicalRole,
) -> dict[str, Any]:
    """Execute `query_realtime_db` or `inspect_db_schema` safely and return JSON-serializable result."""
    t0 = time.perf_counter()

    if tool_name == "inspect_db_schema":
        db_name = str(args.get("database") or "").strip().lower()
        table_name = str(args.get("table_name") or "").strip().strip('"').lower()
        allowed = get_allowed_tables_for_role(effective_role, db_name)
        if not allowed or table_name not in allowed:
            return {
                "ok": False,
                "error": (
                    f"Không có quyền xem schema bảng '{table_name}' trên DB '{db_name}'. "
                    f"Các bảng hợp lệ: {', '.join(sorted(allowed)) or 'không có'}."
                ),
            }
        if not dbs.is_configured(db_name):  # type: ignore[arg-type]
            return {"ok": False, "error": f"Database '{db_name}' chưa được cấu hình."}
        try:
            cols = await dbs.query_rows(
                db_name,  # type: ignore[arg-type]
                """
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = :tbl
                ORDER BY ordinal_position
                """,
                {"tbl": table_name},
            )
            allow_val = effective_role in {"ceo", "admin", "finance"}
            safe_cols = [
                {"column": c["column_name"], "type": c["data_type"]}
                for c in cols
                if not any(m in str(c["column_name"]).lower() for m in _SENSITIVE_OUTPUT_KEY_MARKERS)
                and (allow_val or str(c["column_name"]).lower() not in {"imported_price", "cost_price", "unit_cost", "cogs", "salary", "base_salary"})
            ]
            return {
                "ok": True,
                "database": db_name,
                "table_name": table_name,
                "columns": safe_cols,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
            }
        except ExternalDbUnavailableError as exc:
            return {"ok": False, "error": str(exc)[:260]}

    if tool_name != "query_realtime_db":
        return {"ok": False, "error": f"Unknown tool: {tool_name}"}

    db_name = str(args.get("database") or "").strip().lower()
    sql = str(args.get("sql") or "")
    purpose = str(args.get("purpose") or "Truy vấn dữ liệu realtime").strip()[:120]

    check = validate_realtime_sql(
        database=db_name,
        sql=sql,
        effective_role=effective_role,
    )
    if not check.ok:
        return {"ok": False, "database": db_name, "error": check.error}

    if not dbs.is_configured(db_name):  # type: ignore[arg-type]
        return {"ok": False, "database": db_name, "error": f"Database '{db_name}' hiện không khả dụng."}

    # Wrap with an outer LIMIT safeguard (MAX_RESULT_ROWS + 1 to detect if more rows exist)
    bounded_sql = f"SELECT * FROM ({check.cleaned_sql}) AS _rt_q LIMIT {MAX_RESULT_ROWS + 1}"
    try:
        rows = await dbs.query_rows(db_name, bounded_sql)  # type: ignore[arg-type]
    except ExternalDbUnavailableError as exc:
        err_msg = str(exc)
        logger.warning(
            "realtime_sql_query_error",
            database=db_name,
            role=effective_role,
            purpose=purpose,
            error=err_msg[:220],
        )
        return {
            "ok": False,
            "database": db_name,
            "error": err_msg[:420],
            "hint": "Kiểm tra lại tên cột bằng inspect_db_schema hoặc sửa cú pháp SQL rồi gọi lại query_realtime_db.",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }

    has_more = len(rows) > MAX_RESULT_ROWS
    capped_rows = _sanitize_output_rows(rows[:MAX_RESULT_ROWS], effective_role=effective_role)

    # Ensure valid JSON within MAX_RESULT_JSON_CHARS by trimming tail rows cleanly (never mid-JSON cut!)
    serialized_rows = capped_rows
    while serialized_rows and len(json.dumps(serialized_rows, ensure_ascii=False, separators=(",", ":"))) > MAX_RESULT_JSON_CHARS:
        serialized_rows = serialized_rows[: max(1, int(len(serialized_rows) * 0.75))]
        has_more = True

    latency_ms = int((time.perf_counter() - t0) * 1000)
    logger.info(
        "realtime_sql_query_ok",
        database=db_name,
        role=effective_role,
        purpose=purpose,
        rows=len(serialized_rows),
        has_more=has_more,
        latency_ms=latency_ms,
    )
    return {
        "ok": True,
        "database": db_name,
        "purpose": purpose,
        "row_count": len(serialized_rows),
        "has_more_rows": has_more,
        "latency_ms": latency_ms,
        "rows": serialized_rows,
    }
