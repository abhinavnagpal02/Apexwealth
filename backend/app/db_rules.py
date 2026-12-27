"""
Input rules read live from the database itself, so the schema in
database/apexwealth_schema.sql is the single source of truth for what a
valid value is. Change a column there (NOT NULL, VARCHAR length, DECIMAL
size, DEFAULT, or a simple CHECK such as `x >= 0 AND x <= 100` or
`x IN ('A', 'B')`) and both the API and the frontend forms follow it.

    rules()                       -> {table: {column: rule}}, cached a few seconds
    check("Users", {...})         -> cleaned values, or HTTP 422 with a readable message

GET /schema/rules serves the same rules to the frontend. Anything too complex
to parse here (e.g. a CHECK with OR) is still enforced by MySQL; main.py turns
those errors into 422 responses too.
"""
import hashlib
import json
import re
import time
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException, status

from . import config
from .database import fetch_all

CACHE_SECONDS = 3
INT_RANGES = {
    "tinyint": (-128, 127),
    "smallint": (-32768, 32767),
    "mediumint": (-8388608, 8388607),
    "int": (-2147483648, 2147483647),
    "bigint": (-9223372036854775808, 9223372036854775807),
}

_cache: dict | None = None
_cache_version: str | None = None
_cache_at = 0.0


def _num(v) -> int | float:
    d = Decimal(str(v))
    return int(d) if d == d.to_integral_value() else float(d)


def _tighten(rule: dict, op: str, value) -> None:
    value = _num(value)
    if op in (">", ">="):
        if rule["min"] is None or value > rule["min"] or (value == rule["min"] and op == ">"):
            rule["min"], rule["min_inclusive"] = value, op == ">="
    else:
        if rule["max"] is None or value < rule["max"] or (value == rule["max"] and op == "<"):
            rule["max"], rule["max_inclusive"] = value, op == "<="


def _apply_check(cols: dict, clause: str) -> None:
    """Fold a simple CHECK clause into the column rules; skip anything else."""
    clause = clause.replace("\\'", "'")
    if re.search(r"\bor\b|\bnot\b", clause, re.I):
        return
    for col, op, value in re.findall(r"`(\w+)`\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)", clause):
        if col.lower() in cols:
            _tighten(cols[col.lower()], op, value)
    for col, values in re.findall(r"`(\w+)`\s+in\s*\(([^)]*)\)", clause, re.I):
        if col.lower() in cols:
            cols[col.lower()]["allowed"] = re.findall(r"'((?:[^']|'')*)'", values)


def _load() -> dict:
    db = config.MYSQL_DATABASE
    tables: dict[str, dict] = {}
    for c in fetch_all(
        "SELECT TABLE_NAME, COLUMN_NAME, IS_NULLABLE, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, "
        "NUMERIC_PRECISION, NUMERIC_SCALE, COLUMN_DEFAULT, EXTRA "
        "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s ORDER BY ORDINAL_POSITION",
        (db,),
    ):
        dtype = c["DATA_TYPE"].lower()
        nullable = c["IS_NULLABLE"] == "YES"
        auto = "auto_increment" in (c["EXTRA"] or "").lower()
        rule = {
            "type": dtype,
            "nullable": nullable,
            "required": not nullable and c["COLUMN_DEFAULT"] is None and not auto,
            "default": c["COLUMN_DEFAULT"],
            "max_length": c["CHARACTER_MAXIMUM_LENGTH"],
            "min": None, "min_inclusive": True,
            "max": None, "max_inclusive": True,
            "step": None,
            "allowed": None,
        }
        if dtype in INT_RANGES:
            lo, hi = INT_RANGES[dtype]
            rule.update(min=lo, max=hi, step=1)
        elif dtype == "decimal":
            p, s = c["NUMERIC_PRECISION"], c["NUMERIC_SCALE"]
            limit = _num(Decimal(10) ** (p - s) - Decimal(10) ** -s)
            rule.update(min=-limit, max=limit, step=_num(Decimal(10) ** -s))
        tables.setdefault(c["TABLE_NAME"].lower(), {})[c["COLUMN_NAME"].lower()] = rule

    for c in fetch_all(
        "SELECT tc.TABLE_NAME, cc.CHECK_CLAUSE "
        "FROM information_schema.TABLE_CONSTRAINTS tc "
        "JOIN information_schema.CHECK_CONSTRAINTS cc "
        "  ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME "
        "WHERE tc.CONSTRAINT_SCHEMA = %s AND tc.CONSTRAINT_TYPE = 'CHECK'",
        (db,),
    ):
        _apply_check(tables.get(c["TABLE_NAME"].lower(), {}), c["CHECK_CLAUSE"])
    return tables


def rules() -> dict:
    global _cache, _cache_version, _cache_at
    if _cache is None or time.monotonic() - _cache_at > CACHE_SECONDS:
        _cache = _load()
        _cache_version = hashlib.sha256(json.dumps(_cache, sort_keys=True, default=str).encode()).hexdigest()[:16]
        _cache_at = time.monotonic()
    return _cache


def reset() -> None:
    """Forget the cached rules (called after the schema file is re-applied)."""
    global _cache
    _cache = None


def version() -> str | None:
    """Changes whenever the rules do; the frontend refetches them when it does."""
    try:
        rules()
    except Exception:
        return None  # database unreachable or not created yet
    return _cache_version


def _label(column: str) -> str:
    return column.replace("_", " ").capitalize()


def _fmt_range(rule: dict) -> str:
    lo, hi = rule["min"], rule["max"]
    if lo is not None and hi is not None and rule["min_inclusive"] and rule["max_inclusive"]:
        return f"between {lo} and {hi}"
    parts = []
    if lo is not None:
        parts.append(f"{'at least' if rule['min_inclusive'] else 'greater than'} {lo}")
    if hi is not None:
        parts.append(f"{'at most' if rule['max_inclusive'] else 'less than'} {hi}")
    return " and ".join(parts)


def check(table: str, values: dict) -> dict:
    """Validate values bound for `table` against the live column rules.
    Blank strings count as missing. A missing value becomes NULL if the
    column allows it, else the column's DEFAULT, else a 422 error."""
    cols = rules().get(table.lower(), {})
    cleaned = {}
    for column, value in values.items():
        rule = cols.get(column.lower())
        if rule is None:
            cleaned[column] = value
            continue
        label = _label(column)
        if isinstance(value, str):
            value = value.strip()
        if value is None or value == "":
            if rule["nullable"]:
                cleaned[column] = None
                continue
            if rule["default"] is None:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} is required.")
            value = rule["default"]

        if rule["max_length"] is not None and len(str(value)) > rule["max_length"]:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"{label} can be at most {rule['max_length']} characters.")
        if rule["allowed"] is not None and str(value) not in rule["allowed"]:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"{label} must be one of: {', '.join(rule['allowed'])}.")
        if rule["min"] is not None or rule["max"] is not None:
            try:
                n = Decimal(str(value))
            except InvalidOperation:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} must be a number.")
            lo, hi = rule["min"], rule["max"]
            too_low = lo is not None and (n < lo if rule["min_inclusive"] else n <= lo)
            too_high = hi is not None and (n > hi if rule["max_inclusive"] else n >= hi)
            if too_low or too_high:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{label} must be {_fmt_range(rule)}.")
            if rule["step"] is not None and n % Decimal(str(rule["step"])) != 0:
                places = -Decimal(str(rule["step"])).as_tuple().exponent
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    f"{label} must be a whole number." if places <= 0
                                    else f"{label} can have at most {places} decimal places.")
            value = n if rule["type"] == "decimal" else value
        cleaned[column] = value
    return cleaned
