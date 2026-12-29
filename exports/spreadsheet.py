"""Multi-tab spreadsheet exports (.xlsx, .csv) and optional Google Sheets sync.

The .xlsx and .csv downloads need no OAuth. Google Sheets sync is optional and
only runs when a service-account file and spreadsheet id are configured.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, date, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.config import Settings, get_settings
from db.repository import Repository
from ml.clustering import forecast_programs

PROGRAM_HEADERS = [
    "Program ID",
    "Rank",
    "Fit Score",
    "Risk Tier",
    "Recommended Start",
    "Institution",
    "Program Name",
    "Degree",
    "Country",
    "Funding Type",
    "Admission Deadline",
    "Funding Deadline",
    "Priority Deadline",
    "Cycle Status",
    "Confidence",
    "Confidence Score",
    "User Status",
    "Source URL",
    "Scraped At",
    "Evidence Snippet",
    "Manual Overrides",
]
DEADLINE_HEADERS = [
    "Institution",
    "Program Name",
    "Deadline Type",
    "Deadline Date",
    "Days Left",
    "Risk Tier",
    "Effort Score",
    "Lead Days",
    "Recommended Start",
    "Bottleneck Week",
    "Risk Reason",
    "Cycle Status",
    "Confidence",
]
BOTTLENECK_HEADERS = [
    "Week Start",
    "ISO Week",
    "Deadlines",
    "Total Effort",
    "Bottleneck",
    "Dense Cluster",
    "Program IDs",
]
DOCS_HEADERS = [
    "Institution",
    "Program Name",
    "Item",
    "Kind",
    "Required",
    "Evidence Snippet",
    "Source URL",
    "User Status",
]
CHANGELOG_HEADERS = [
    "Detected At",
    "Institution",
    "Program Name",
    "Field Changed",
    "Old Value",
    "New Value",
]
DEADLINE_KINDS = (
    ("admission_deadline", "Admission"),
    ("funding_deadline", "Funding"),
    ("priority_deadline", "Priority"),
)
TAB_NAMES = ("Programs", "Deadlines & Risk", "Essay & Docs Checklist", "Change Log")
HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
HEADER_FONT = Font(bold=True, color="FFFFFF")


class SpreadsheetError(RuntimeError):
    pass


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _json_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _programs_matrix(rows: list[dict[str, Any]]) -> list[list[Any]]:
    matrix: list[list[Any]] = [list(PROGRAM_HEADERS)]
    for row in rows:
        matrix.append(
            [
                row.get("program_id"),
                row.get("rank_position"),
                row.get("fit_score"),
                row.get("risk_tier"),
                row.get("recommended_start_date"),
                row.get("institution"),
                row.get("program_name"),
                row.get("degree"),
                row.get("country"),
                row.get("funding_type"),
                row.get("admission_deadline"),
                row.get("funding_deadline"),
                row.get("priority_deadline"),
                row.get("cycle_status"),
                row.get("confidence_label"),
                row.get("confidence_score"),
                row.get("user_status"),
                row.get("source_url"),
                row.get("scraped_at"),
                row.get("evidence_snippet"),
                row.get("manual_overrides") or {},
            ]
        )
    return matrix


def _deadlines_matrix(
    rows: list[dict[str, Any]], forecast: dict[str, Any], today: date
) -> list[list[Any]]:
    items: list[tuple[date, str, list[Any]]] = []
    per_program = forecast.get("programs") or {}
    for row in rows:
        program_id = str(row.get("program_id") or "")
        program_forecast = per_program.get(program_id) or {}
        for field, label in DEADLINE_KINDS:
            deadline = _as_date(row.get(field))
            if deadline is None:
                continue
            items.append(
                (
                    deadline,
                    str(row.get("institution") or ""),
                    [
                        row.get("institution"),
                        row.get("program_name"),
                        label,
                        deadline,
                        (deadline - today).days,
                        program_forecast.get("risk_tier") or row.get("risk_tier"),
                        program_forecast.get("effort_score"),
                        program_forecast.get("lead_days"),
                        program_forecast.get("recommended_start_date")
                        or row.get("recommended_start_date"),
                        "Yes" if program_forecast.get("bottleneck_week") else "No",
                        program_forecast.get("reason"),
                        row.get("cycle_status"),
                        row.get("confidence_label"),
                    ],
                )
            )
    items.sort(key=lambda item: (item[0], item[1]))
    return [list(DEADLINE_HEADERS), *[item[2] for item in items]]


def _bottleneck_matrix(weeks: list[dict[str, Any]]) -> list[list[Any]]:
    matrix: list[list[Any]] = [list(BOTTLENECK_HEADERS)]
    for week in weeks:
        matrix.append(
            [
                week.get("week_start"),
                week.get("iso_week"),
                week.get("deadline_count"),
                week.get("total_effort"),
                "Yes" if week.get("bottleneck") else "No",
                "Yes" if week.get("dense_cluster") else "No",
                ", ".join(str(pid) for pid in (week.get("program_ids") or [])),
            ]
        )
    return matrix


def _docs_matrix(rows: list[dict[str, Any]]) -> list[list[Any]]:
    matrix: list[list[Any]] = [list(DOCS_HEADERS)]
    for row in rows:
        docs = row.get("docs_and_essays") or []
        for item in docs:
            if not isinstance(item, dict):
                item = {"item": str(item)}
            matrix.append(
                [
                    row.get("institution"),
                    row.get("program_name"),
                    item.get("item"),
                    item.get("kind") or "other",
                    "Yes" if item.get("required", True) else "No",
                    item.get("evidence_snippet"),
                    row.get("source_url"),
                    row.get("user_status"),
                ]
            )
    return matrix


def _changelog_matrix(events: list[dict[str, Any]]) -> list[list[Any]]:
    matrix: list[list[Any]] = [list(CHANGELOG_HEADERS)]
    for event in events:
        matrix.append(
            [
                event.get("detected_at"),
                event.get("institution"),
                event.get("program_name"),
                event.get("field_changed"),
                event.get("old_value"),
                event.get("new_value"),
            ]
        )
    return matrix


def _deadlines_sheet_matrix(
    rows: list[dict[str, Any]], forecast: dict[str, Any], today: date
) -> list[list[Any]]:
    deadlines = _deadlines_matrix(rows, forecast, today)
    bottlenecks = _bottleneck_matrix(forecast.get("weeks") or [])
    return [*deadlines, [], *bottlenecks]


def _sheet_matrices(
    rows: list[dict[str, Any]],
    *,
    change_events: list[dict[str, Any]] | None,
    generated_at: datetime,
) -> dict[str, list[list[Any]]]:
    today = generated_at.date()
    forecast = forecast_programs(rows, today=today)
    return {
        "Programs": _programs_matrix(rows),
        "Deadlines & Risk": _deadlines_sheet_matrix(rows, forecast, today),
        "Essay & Docs Checklist": _docs_matrix(rows),
        "Change Log": _changelog_matrix(change_events or []),
    }


def _cell(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date,)):
        return value
    if isinstance(value, (list, dict)):
        return _json_value(value)
    return value


def _text_length(value: Any) -> int:
    if value is None:
        return 0
    return len(str(value))


def _write_matrix(ws: Any, matrix: list[list[Any]], start_row: int = 1) -> int:
    """Write one table with a styled header; return the next free row number."""
    widths: dict[int, int] = {}
    for row_offset, row in enumerate(matrix):
        for col_offset, value in enumerate(row):
            cell = ws.cell(
                row=start_row + row_offset, column=col_offset + 1, value=_cell(value)
            )
            if row_offset == 0:
                cell.font = HEADER_FONT
                cell.fill = HEADER_FILL
                cell.alignment = Alignment(vertical="center", wrap_text=True)
            elif isinstance(value, date) and not isinstance(value, datetime):
                cell.number_format = "YYYY-MM-DD"
            length = _text_length(value)
            if length > widths.get(col_offset, 0):
                widths[col_offset] = length
    header_row = start_row
    last_row = start_row + len(matrix) - 1
    last_col = max((len(row) for row in matrix), default=1)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    if matrix and len(matrix) > 1:
        ws.auto_filter.ref = (
            f"A{header_row}:{get_column_letter(last_col)}{last_row}"
        )
    for col_offset, width in widths.items():
        current = ws.column_dimensions[get_column_letter(col_offset + 1)].width or 0
        ws.column_dimensions[get_column_letter(col_offset + 1)].width = min(
            max(current, width + 2, 12), 60
        )
    return last_row + 2


def build_workbook(
    rows: list[dict[str, Any]],
    *,
    change_events: list[dict[str, Any]] | None = None,
    generated_at: datetime | None = None,
) -> bytes:
    """Build the multi-tab .xlsx (Programs, Deadlines & Risk, Essay & Docs, Change Log)."""
    generated_at = generated_at or datetime.now(UTC)
    matrices = _sheet_matrices(rows, change_events=change_events, generated_at=generated_at)
    workbook = Workbook()
    default_sheet = workbook.active
    workbook.remove(default_sheet)
    for name in TAB_NAMES:
        ws = workbook.create_sheet(title=name)
        if name == "Deadlines & Risk":
            today = generated_at.date()
            forecast = forecast_programs(rows, today=today)
            deadlines = _deadlines_matrix(rows, forecast, today)
            _write_matrix(ws, deadlines, start_row=1)
            _write_matrix(
                ws,
                _bottleneck_matrix(forecast.get("weeks") or []),
                start_row=len(deadlines) + 3,
            )
            ws.auto_filter.ref = None
            ws.freeze_panes = "A2"
        else:
            _write_matrix(ws, matrices[name])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (list, dict)):
        return _json_value(value)
    return str(value)


def build_csv(rows: list[dict[str, Any]]) -> str:
    """Build the Programs CSV (same columns as the Programs xlsx tab)."""
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    for matrix_row in _programs_matrix(rows):
        writer.writerow([_csv_value(value) for value in matrix_row])
    return output.getvalue()


def export_workspace_xlsx(
    repo: Repository, workspace_id: str, *, generated_at: datetime | None = None
) -> bytes:
    rows = repo.list_workspace_programs(workspace_id)
    events = repo.list_workspace_change_events(workspace_id)
    return build_workbook(rows, change_events=events, generated_at=generated_at)


def export_workspace_csv(repo: Repository, workspace_id: str) -> str:
    return build_csv(repo.list_workspace_programs(workspace_id))


def _sheet_value(value: Any) -> str:
    return _csv_value(value)

import json

def sync_to_google_sheets(
    rows: list[dict[str, Any]],
    *,
    settings: Settings | None = None,
    change_events: list[dict[str, Any]] | None = None,
    spreadsheet_id: str | None = None,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Push all four tabs to an existing Google Sheet (optional, OAuth-based)."""
    settings = settings or get_settings()
    target_id = (spreadsheet_id or settings.google_sheets_id).strip()
    service_json = settings.google_service_account_json.strip()
    service_file = settings.google_service_account_file.strip()
    if (not service_json and not service_file) or not target_id:
        raise SpreadsheetError(
            "Google Sheets sync is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON "
            "(or GOOGLE_SERVICE_ACCOUNT_FILE) and GOOGLE_SHEETS_ID, or use the .xlsx / .csv download instead."
        )
    try:
        import gspread
    except ImportError as exc:  # pragma: no cover - depends on optional install
        raise SpreadsheetError(
            "Google Sheets sync needs the gspread package. Use the .xlsx download instead."
        ) from exc
    generated_at = generated_at or datetime.now(UTC)
    matrices = _sheet_matrices(rows, change_events=change_events, generated_at=generated_at)
    try:
        if service_json:
            client = gspread.service_account_from_dict(json.loads(service_json))
        else:
            client = gspread.service_account(filename=service_file)
        workbook = client.open_by_key(target_id)
    except Exception as exc:
        raise SpreadsheetError(f"Google Sheets connection failed: {exc}") from exc
    synced: list[str] = []
    for name in TAB_NAMES:
        values = [[_sheet_value(value) for value in row] for row in matrices[name]]
        try:
            worksheet = workbook.worksheet(name)
            worksheet.clear()
        except Exception:
            worksheet = workbook.add_worksheet(
                title=name, rows=max(len(values), 1), cols=max(len(values[0]), 1)
            )
        try:
            worksheet.update(values=values, range_name="A1")
        except Exception as exc:
            raise SpreadsheetError(f"Google Sheets update failed for tab {name}: {exc}") from exc
        synced.append(name)
    return {"spreadsheet_id": target_id, "tabs": synced, "rows": len(rows)}


def sync_workspace_to_google_sheets(
    repo: Repository, workspace_id: str, *, settings: Settings | None = None
) -> dict[str, Any]:
    rows = repo.list_workspace_programs(workspace_id)
    events = repo.list_workspace_change_events(workspace_id)
    return sync_to_google_sheets(rows, settings=settings, change_events=events)
