"""Streamlit UI for Omowe: profiler chat, live trace and editable sheet.

The UI talks only to the FastAPI backend over HTTP (REST + SSE), so agent,
db and ml modules never import Streamlit.
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
import pandas as pd
import streamlit as st

from app.config import get_settings

API_BASE = os.getenv("OMOWE_API_URL") or get_settings().app_base_url.rstrip("/")

OVERRIDE_COLUMNS = [
    "institution",
    "program_name",
    "degree",
    "country",
    "funding_type",
    "admission_deadline",
    "funding_deadline",
    "priority_deadline",
]
DISPLAY_COLUMNS = [
    "program_id",
    "institution",
    "program_name",
    "degree",
    "country",
    "funding_type",
    "admission_deadline",
    "funding_deadline",
    "priority_deadline",
    "cycle_status",
    "confidence_label",
    "user_status",
    "source_url",
    "evidence_snippet",
]
LOCKED_COLUMNS = [
    "program_id",
    "cycle_status",
    "confidence_label",
    "source_url",
    "evidence_snippet",
]
USER_STATUSES = ["shortlist", "maybe", "skip", "applied", "submitted"]
FUNDING_VALUES = ["full", "partial", "self", "unspecified"]


class ApiError(RuntimeError):
    pass


def _detail(response: httpx.Response) -> str:
    try:
        data = response.json()
        if isinstance(data, dict) and "detail" in data:
            return str(data["detail"])
    except ValueError:
        pass
    return f"HTTP {response.status_code}"


def api_request(method: str, path: str, json_body: dict[str, Any] | None = None) -> Any:
    try:
        with httpx.Client(base_url=API_BASE, timeout=60.0) as client:
            response = client.request(method, path, json=json_body)
    except httpx.HTTPError as exc:
        raise ApiError(f"Cannot reach the backend at {API_BASE}: {exc}") from exc
    if response.status_code >= 400:
        raise ApiError(_detail(response))
    return response.json()


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value)


def _format_trace(events: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for event in events[-80:]:
        ts = str(event.get("ts", ""))[11:19]
        level = str(event.get("level", "info")).upper()
        stage = str(event.get("stage", ""))
        message = str(event.get("message", ""))
        lines.append(f"`{ts}` **{stage}** [{level}] {message}")
    return "\n\n".join(lines) if lines else "_No trace events yet._"


def stream_trace(job_id: str, placeholder: Any) -> None:
    """Consume the SSE trace endpoint and paint events into a placeholder."""
    events: list[dict[str, Any]] = []
    url = f"{API_BASE}/api/jobs/{job_id}/trace"
    try:
        with httpx.Client(timeout=None) as client, client.stream("GET", url) as response:
            if response.status_code >= 400:
                placeholder.error(f"Trace stream failed: HTTP {response.status_code}")
                return
            event_name = ""
            for line in response.iter_lines():
                if line.startswith("event:"):
                    event_name = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    raw = line.split(":", 1)[1].strip()
                    try:
                        data = json.loads(raw)
                    except ValueError:
                        continue
                    if event_name == "trace":
                        events.append(data)
                        st.session_state.trace = events
                        placeholder.markdown(_format_trace(events))
                    elif event_name == "done":
                        placeholder.markdown(_format_trace(events))
                        return
                    elif event_name == "error":
                        placeholder.error(str(data))
                        return
    except httpx.HTTPError as exc:
        placeholder.error(f"Trace stream disconnected: {exc}")


def _init_state() -> None:
    defaults: dict[str, Any] = {
        "workspace_id": None,
        "owner_email": "",
        "history": [],
        "profile": None,
        "missing_fields": [],
        "job_id": None,
        "trace": [],
        "programs": [],
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _load_workspace(workspace_id: str) -> None:
    data = api_request("GET", f"/api/workspaces/{workspace_id}")
    st.session_state.workspace_id = data["workspace_id"]
    st.session_state.owner_email = data["owner_email"]
    st.session_state.history = data.get("history") or []
    st.session_state.profile = data.get("profile")
    st.session_state.missing_fields = data.get("missing_fields") or []


def _refresh_programs() -> None:
    workspace_id = st.session_state.workspace_id
    if not workspace_id:
        st.session_state.programs = []
        return
    st.session_state.programs = api_request("GET", f"/api/workspaces/{workspace_id}/programs")


def _apply_sheet_edits(
    original: pd.DataFrame, edited: pd.DataFrame, scraps: dict[str, dict[str, str]]
) -> int:
    workspace_id = st.session_state.workspace_id
    applied = 0
    for index in range(len(original)):
        program_id = str(original.at[index, "program_id"])
        payload: dict[str, Any] = {}
        new_status = _text(edited.at[index, "user_status"]).strip()
        if new_status and new_status != _text(original.at[index, "user_status"]):
            payload["user_status"] = new_status
        overrides: dict[str, Any] = {}
        scraped = scraps.get(program_id, {})
        for column in OVERRIDE_COLUMNS:
            before = _text(original.at[index, column]).strip()
            after = _text(edited.at[index, column]).strip()
            if before == after:
                continue
            if after == scraped.get(column, "").strip():
                overrides[column] = None
            else:
                overrides[column] = after or None
        if overrides:
            payload["manual_overrides"] = overrides
        if not payload:
            continue
        try:
            api_request("PATCH", f"/api/workspaces/{workspace_id}/programs/{program_id}", payload)
            applied += 1
        except ApiError as exc:
            st.error(f"Could not save row {program_id}: {exc}")
    return applied


def render_sidebar() -> None:
    with st.sidebar:
        st.header("Workspace")
        email = st.text_input("Owner email", value=st.session_state.owner_email)
        if st.button("Open workspace", use_container_width=True):
            if not email.strip():
                st.error("Enter an email address.")
            else:
                try:
                    data = api_request("POST", "/api/workspaces", {"owner_email": email.strip()})
                    _load_workspace(data["workspace_id"])
                    st.session_state.programs = []
                    st.session_state.job_id = None
                    st.session_state.trace = []
                    st.rerun()
                except ApiError as exc:
                    st.error(str(exc))

        if st.session_state.profile is not None:
            with st.expander("Applicant profile", expanded=False):
                st.json(st.session_state.profile)
            missing = st.session_state.missing_fields
            if missing:
                st.caption("Still needed: " + ", ".join(missing))
            else:
                st.success("Profile is ready.")

        st.divider()
        st.subheader("Run search")
        mode_label = st.radio("Mode", ["Quick (3–10)", "Deep (11–150)"], index=0)
        mode = "quick" if mode_label.startswith("Quick") else "deep"
        low, high = (3, 10) if mode == "quick" else (11, 150)
        target_count = st.number_input(
            "Target programs", min_value=low, max_value=high, value=5 if mode == "quick" else 15
        )
        if st.button(
            "Start run",
            use_container_width=True,
            disabled=not st.session_state.workspace_id,
        ):
            try:
                job = api_request(
                    "POST",
                    "/api/jobs",
                    {
                        "workspace_id": st.session_state.workspace_id,
                        "mode": mode,
                        "target_count": int(target_count),
                    },
                )
                st.session_state.job_id = job["id"]
                st.session_state.trace = []
                st.rerun()
            except ApiError as exc:
                st.error(str(exc))


def render_chat() -> None:
    st.subheader("Profiler chat")
    if not st.session_state.workspace_id:
        st.info("Open or create a workspace in the sidebar to start the profiler chat.")
        return
    for message in st.session_state.history:
        role = message.get("role", "assistant")
        with st.chat_message(role if role in ("user", "assistant") else "assistant"):
            st.markdown(message.get("content", ""))
    prompt = st.chat_input("Tell me about your study plans…")
    if prompt:
        try:
            data = api_request(
                "POST",
                f"/api/workspaces/{st.session_state.workspace_id}/profiler/turn",
                {"message": prompt},
            )
            st.session_state.history = data["history"]
            st.session_state.profile = data["profile"]
            st.session_state.missing_fields = data["missing_fields"]
            st.rerun()
        except ApiError as exc:
            st.error(str(exc))


def render_trace() -> None:
    job_id = st.session_state.job_id
    if not job_id:
        return
    st.subheader("Live execution trace")
    placeholder = st.empty()
    try:
        job = api_request("GET", f"/api/jobs/{job_id}")
    except ApiError as exc:
        st.error(str(exc))
        return
    if job["status"] in ("completed", "partial", "failed"):
        events = job.get("trace_log") or st.session_state.trace
        st.session_state.trace = events
        placeholder.markdown(_format_trace(events))
        st.caption(
            f"Job {job_id}: {job['status']} — "
            f"{job['completed_count']}/{job['target_count']} programs saved"
        )
        return
    stream_trace(job_id, placeholder)
    # The job reached a terminal state: reload the workspace table once.
    st.session_state.job_id = None
    st.rerun()


def render_sheet() -> None:
    st.subheader("Live sheet")
    if not st.session_state.workspace_id:
        st.info("Open a workspace to see saved programs.")
        return
    if st.button("Refresh sheet"):
        _refresh_programs()

    programs: list[dict[str, Any]] = st.session_state.programs
    if not programs:
        st.caption("No programs saved yet. Finish the profiler chat, then start a run.")
        return

    scraps: dict[str, dict[str, str]] = {}
    rows: list[dict[str, str]] = []
    for program in programs:
        program_id = str(program["program_id"])
        scraped = program.get("scraped_values") or {}
        scraps[program_id] = {column: _text(scraped.get(column)) for column in OVERRIDE_COLUMNS}
        rows.append({column: _text(program.get(column)) for column in DISPLAY_COLUMNS})
    original = pd.DataFrame(rows, columns=DISPLAY_COLUMNS)

    column_config: dict[str, Any] = {
        "program_id": None,  # hide technical id
        "user_status": st.column_config.SelectboxColumn(
            "user_status", options=USER_STATUSES, required=True
        ),
        "funding_type": st.column_config.SelectboxColumn(
            "funding_type", options=FUNDING_VALUES
        ),
    }
    edited = st.data_editor(
        original,
        key="sheet_editor",
        hide_index=True,
        num_rows="fixed",
        disabled=LOCKED_COLUMNS,
        column_config=column_config,
        use_container_width=True,
    )
    applied = _apply_sheet_edits(original, edited, scraps)
    if applied:
        _refresh_programs()
        st.toast(f"Saved {applied} row change(s).")

    st.divider()
    st.subheader("Evidence")
    labels = [
        f"{p.get('institution') or '—'} — {p.get('program_name') or '—'}"
        for p in programs
    ]
    chosen = st.selectbox("Select a program", range(len(programs)), format_func=labels.__getitem__)
    selected = programs[int(chosen)]
    left, right = st.columns(2)
    with left:
        st.markdown(f"**Source URL:** {selected.get('source_url', '')}")
        st.markdown(f"**Scraped at:** {_text(selected.get('scraped_at'))}")
        st.markdown(f"**Confidence:** {selected.get('confidence_label')}")
        overrides = selected.get("manual_overrides") or {}
        st.markdown(
            "**Manual overrides (locked):** "
            + (", ".join(sorted(overrides)) if overrides else "none")
        )
    with right:
        st.markdown("**Evidence snippet (verbatim from the fetched page):**")
        st.code(str(selected.get("evidence_snippet", "")), language=None)
    docs = selected.get("docs_and_essays") or []
    if docs:
        st.markdown("**Documents and essays:**")
        for item in docs:
            st.markdown(f"- {item.get('item')} ({item.get('kind')})")


def main() -> None:
    st.set_page_config(page_title="Omowe", layout="wide")
    _init_state()
    st.title("Omowe — Scholarship AI Agent")
    render_sidebar()

    if (
        st.session_state.workspace_id
        and st.session_state.profile is not None
        and not st.session_state.programs
        and st.session_state.job_id is None
    ):
        try:
            _refresh_programs()
        except ApiError as exc:
            st.error(str(exc))

    chat_col, sheet_col = st.columns([2, 3])
    with chat_col:
        render_chat()
        render_trace()
    with sheet_col:
        render_sheet()


if __name__ == "__main__":
    main()
