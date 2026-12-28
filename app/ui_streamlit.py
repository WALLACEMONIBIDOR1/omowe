"""Streamlit UI for Omowe: profiler chat, live trace, editable sheet, risk charts and ML evaluation.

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
    "rank_position",
    "rank_delta",
    "fit_score",
    "risk_tier",
    "recommended_start_date",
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
    "rank_position",
    "rank_delta",
    "fit_score",
    "risk_tier",
    "recommended_start_date",
    "cycle_status",
    "confidence_label",
    "source_url",
    "evidence_snippet",
]
USER_STATUSES = ["shortlist", "maybe", "skip", "applied", "submitted"]
FUNDING_VALUES = ["full", "partial", "self", "unspecified"]
WEIGHT_KEYS = [
    "semantic_similarity",
    "gpa_margin",
    "funding_match",
    "country_match",
    "waiver_compatibility",
    "choice_tier",
]
DEFAULT_WEIGHTS = {
    "semantic_similarity": 0.35,
    "gpa_margin": 0.10,
    "funding_match": 0.20,
    "country_match": 0.15,
    "waiver_compatibility": 0.05,
    "choice_tier": 0.15,
}
RISK_ORDER = ["Low", "Moderate", "High"]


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


def api_request(
    method: str, path: str, json_body: dict[str, Any] | None = None, timeout: float = 120.0
) -> Any:
    try:
        with httpx.Client(base_url=API_BASE, timeout=timeout) as client:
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
        "ml_summary": None,
        "ml_eval": None,
        "weights": dict(DEFAULT_WEIGHTS),
        "feedback_alpha": 0.2,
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
    st.session_state.ml_summary = None
    st.session_state.ml_eval = None


def _refresh_programs() -> None:
    workspace_id = st.session_state.workspace_id
    if not workspace_id:
        st.session_state.programs = []
        return
    programs = api_request("GET", f"/api/workspaces/{workspace_id}/programs")
    programs.sort(
        key=lambda p: (
            p.get("rank_position") is None,
            p.get("rank_position") or 10**6,
            str(p.get("institution") or ""),
        )
    )
    st.session_state.programs = programs


def _refresh_summary() -> None:
    workspace_id = st.session_state.workspace_id
    if not workspace_id:
        st.session_state.ml_summary = None
        return
    try:
        summary = api_request("GET", f"/api/workspaces/{workspace_id}/ml/summary")
        st.session_state.ml_summary = summary
        weights = summary.get("weights")
        if isinstance(weights, dict) and weights:
            st.session_state.weights = {
                key: round(float(weights.get(key, DEFAULT_WEIGHTS[key])), 4)
                for key in WEIGHT_KEYS
            }
    except ApiError as exc:
        st.warning(f"ML summary unavailable: {exc}")


def _refresh_evaluation() -> None:
    workspace_id = st.session_state.workspace_id
    if not workspace_id:
        st.session_state.ml_eval = None
        return
    try:
        st.session_state.ml_eval = api_request(
            "GET", f"/api/workspaces/{workspace_id}/ml/evaluation"
        )
    except ApiError as exc:
        st.warning(f"ML evaluation unavailable: {exc}")


def _rescore(weights: dict[str, float] | None = None, alpha: float | None = None) -> None:
    workspace_id = st.session_state.workspace_id
    if not workspace_id:
        return
    payload: dict[str, Any] = {}
    if weights is not None:
        payload["weights"] = weights
    if alpha is not None:
        payload["feedback_alpha"] = alpha
    try:
        result = api_request(
            "POST", f"/api/workspaces/{workspace_id}/rescore", payload, timeout=300.0
        )
        st.toast(
            f"Scored {result.get('scored', 0)} programs"
            + (" (feedback re-rank active)" if result.get("feedback", {}).get("fitted") else "")
        )
        _refresh_programs()
        _refresh_summary()
    except ApiError as exc:
        st.error(str(exc))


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

        st.divider()
        st.subheader("Fit weights")
        current = st.session_state.weights
        new_weights: dict[str, float] = {}
        for key in WEIGHT_KEYS:
            new_weights[key] = st.slider(
                key.replace("_", " "),
                min_value=0.0,
                max_value=1.0,
                value=float(current.get(key, DEFAULT_WEIGHTS[key])),
                step=0.05,
                key=f"weight_{key}",
            )
        alpha = st.slider(
            "Feedback re-rank strength",
            min_value=0.0,
            max_value=1.0,
            value=float(st.session_state.feedback_alpha),
            step=0.05,
            key="feedback_alpha_slider",
        )
        st.session_state.weights = new_weights
        st.session_state.feedback_alpha = alpha
        if st.button(
            "Recalculate scores",
            use_container_width=True,
            disabled=not st.session_state.workspace_id,
        ):
            _rescore(weights=new_weights, alpha=alpha)
            st.rerun()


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
    _refresh_programs()
    _refresh_summary()
    st.rerun()


def render_sheet() -> None:
    st.subheader("Live sheet")
    if not st.session_state.workspace_id:
        st.info("Open a workspace to see saved programs.")
        return
    if st.button("Refresh sheet"):
        _refresh_programs()
        _refresh_summary()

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
        breakdown = program.get("score_breakdown") or {}
        delta = breakdown.get("rank_delta")
        if isinstance(delta, int):
            delta_text = f"▲ {delta}" if delta > 0 else (f"▼ {abs(delta)}" if delta < 0 else "–")
        else:
            delta_text = ""
        row = {column: _text(program.get(column)) for column in DISPLAY_COLUMNS}
        row["rank_delta"] = delta_text
        rows.append(row)
    original = pd.DataFrame(rows, columns=DISPLAY_COLUMNS)

    column_config: dict[str, Any] = {
        "program_id": None,  # hide technical id
        "user_status": st.column_config.SelectboxColumn(
            "user_status", options=USER_STATUSES, required=True
        ),
        "funding_type": st.column_config.SelectboxColumn(
            "funding_type", options=FUNDING_VALUES
        ),
        "fit_score": st.column_config.NumberColumn("fit_score", format="%.3f"),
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
        _refresh_summary()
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
    breakdown = selected.get("score_breakdown") or {}
    with left:
        st.markdown(f"**Source URL:** {selected.get('source_url', '')}")
        st.markdown(f"**Scraped at:** {_text(selected.get('scraped_at'))}")
        st.markdown(f"**Confidence:** {selected.get('confidence_label')}")
        st.markdown(f"**Fit score:** {selected.get('fit_score')}")
        st.markdown(f"**Risk tier:** {selected.get('risk_tier')}")
        st.markdown(f"**Recommended start:** {_text(selected.get('recommended_start_date'))}")
        overrides = selected.get("manual_overrides") or {}
        st.markdown(
            "**Manual overrides (locked):** "
            + (", ".join(sorted(overrides)) if overrides else "none")
        )
    with right:
        st.markdown("**Evidence snippet (verbatim from the fetched page):**")
        st.code(str(selected.get("evidence_snippet", "")), language=None)
    if breakdown:
        st.markdown("**Score breakdown:**")
        feature_rows = [
            {
                "feature": key,
                "value": breakdown.get(key),
                "weight": (breakdown.get("weights") or {}).get(key),
                "weighted": (breakdown.get("weighted") or {}).get(key),
            }
            for key in WEIGHT_KEYS
        ]
        st.dataframe(pd.DataFrame(feature_rows), hide_index=True, use_container_width=True)
        if breakdown.get("risk_reason"):
            st.caption(f"Risk reason: {breakdown['risk_reason']}")
        st.caption(
            f"Base rank: {breakdown.get('base_rank')} | Feedback rank: "
            f"{breakdown.get('feedback_rank')} | Rank delta: {breakdown.get('rank_delta')}"
        )
    docs = selected.get("docs_and_essays") or []
    if docs:
        st.markdown("**Documents and essays:**")
        for item in docs:
            st.markdown(f"- {item.get('item')} ({item.get('kind')})")


def _peak_crunch_chart(weeks: list[dict[str, Any]]) -> None:
    if not weeks:
        st.caption("No upcoming deadlines to cluster yet.")
        return
    frame = pd.DataFrame(
        [
            {
                "week_start": week.get("week_start"),
                "deadline_count": week.get("deadline_count", 0),
                "total_effort": week.get("total_effort", 0.0),
                "bottleneck": "Bottleneck" if week.get("bottleneck") else "Normal",
                "iso_week": week.get("iso_week", ""),
            }
            for week in weeks
        ]
    )
    try:
        import altair as alt

        chart = (
            alt.Chart(frame)
            .mark_bar()
            .encode(
                x=alt.X("week_start:T", title="Deadline week"),
                y=alt.Y("deadline_count:Q", title="Deadlines in week"),
                color=alt.Color(
                    "bottleneck:N",
                    scale=alt.Scale(
                        domain=["Bottleneck", "Normal"], range=["#d62728", "#4c78a8"]
                    ),
                    legend=alt.Legend(title=None),
                ),
                tooltip=[
                    "week_start:T",
                    "iso_week:N",
                    "deadline_count:Q",
                    "total_effort:Q",
                    "bottleneck:N",
                ],
            )
            .properties(height=320)
        )
        st.altair_chart(chart, use_container_width=True)
    except Exception:
        st.bar_chart(frame.set_index("week_start")["deadline_count"])


def render_risk() -> None:
    st.subheader("Deadline risk")
    if not st.session_state.workspace_id:
        st.info("Open a workspace to see deadline risk.")
        return
    if st.session_state.ml_summary is None:
        _refresh_summary()
    summary = st.session_state.ml_summary or {}
    weeks = summary.get("weeks") or []
    risk_counts = summary.get("risk_counts") or {}

    st.markdown("**Peak crunch weeks**")
    _peak_crunch_chart(weeks)
    bottleneck_weeks = summary.get("bottleneck_weeks") or []
    st.caption(
        f"{len(bottleneck_weeks)} bottleneck week(s) flagged out of {len(weeks)} upcoming week(s)."
    )

    left, right = st.columns(2)
    with left:
        st.markdown("**Risk tier distribution**")
        if risk_counts:
            risk_frame = pd.DataFrame(
                {
                    "risk_tier": RISK_ORDER,
                    "programs": [risk_counts.get(tier, 0) for tier in RISK_ORDER],
                }
            )
            st.bar_chart(risk_frame.set_index("risk_tier")["programs"])
        else:
            st.caption("Run 'Recalculate scores' to forecast risk tiers.")
    with right:
        st.markdown("**Bottleneck weeks**")
        if bottleneck_weeks:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "week_start": week.get("week_start"),
                            "iso_week": week.get("iso_week"),
                            "deadlines": week.get("deadline_count"),
                            "total_effort": week.get("total_effort"),
                        }
                        for week in bottleneck_weeks
                    ]
                ),
                hide_index=True,
                use_container_width=True,
            )
        else:
            st.caption("No bottleneck weeks.")

    programs = st.session_state.programs
    if programs:
        st.markdown("**Per-program forecast**")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "rank": p.get("rank_position"),
                        "institution": p.get("institution"),
                        "program_name": p.get("program_name"),
                        "risk_tier": p.get("risk_tier"),
                        "recommended_start_date": _text(p.get("recommended_start_date")),
                        "earliest_deadline": (p.get("score_breakdown") or {}).get(
                            "earliest_deadline"
                        ),
                        "effort_score": (p.get("score_breakdown") or {}).get("effort_score"),
                        "reason": (p.get("score_breakdown") or {}).get("risk_reason"),
                    }
                    for p in programs
                ]
            ),
            hide_index=True,
            use_container_width=True,
        )


def render_evaluation() -> None:
    st.subheader("ML Evaluation")
    if not st.session_state.workspace_id:
        st.info("Open a workspace to see ML evaluation metrics.")
        return
    if st.session_state.ml_eval is None:
        _refresh_evaluation()
    evaluation = st.session_state.ml_eval or {}
    metrics = evaluation.get("metrics")
    if not metrics:
        st.info(
            "No trained confidence model metrics yet. Run "
            "`python -m scripts.collect_confidence_data` then `python -m ml.train_confidence`."
        )
    else:
        st.caption(
            f"Samples: {metrics.get('samples')} {metrics.get('label_counts')} | "
            f"CV folds: {metrics.get('cv_folds')} | selected model: {metrics.get('selected_model')}"
        )
        model_rows = []
        for name, result in (metrics.get("models") or {}).items():
            model_rows.append(
                {
                    "model": name,
                    "accuracy": result.get("accuracy"),
                    "macro_precision": result.get("macro_precision"),
                    "macro_recall": result.get("macro_recall"),
                    "macro_f1": result.get("macro_f1"),
                    "weighted_f1": result.get("weighted_f1"),
                }
            )
        st.markdown("**Cross-validation metrics**")
        st.dataframe(pd.DataFrame(model_rows), hide_index=True, use_container_width=True)

        labels = metrics.get("labels") or []
        matrix = metrics.get("confusion_matrix") or []
        if labels and matrix:
            st.markdown("**Confusion matrix (rows = true, columns = predicted)**")
            st.dataframe(
                pd.DataFrame(matrix, index=labels, columns=labels),
                use_container_width=True,
            )

        per_class_rows = []
        selected = (metrics.get("models") or {}).get(metrics.get("selected_model"), {})
        for label, values in (selected.get("per_class") or {}).items():
            per_class_rows.append({"label": label, **values})
        if per_class_rows:
            st.markdown("**Per-class precision / recall / F1**")
            st.dataframe(pd.DataFrame(per_class_rows), hide_index=True, use_container_width=True)

        importance = metrics.get("feature_importance") or {}
        if importance:
            st.markdown(
                f"**Feature importance** ({metrics.get('feature_importance_method')})"
            )
            imp_frame = pd.DataFrame(
                {"feature": list(importance), "importance": list(importance.values())}
            ).sort_values("importance", ascending=False)
            st.bar_chart(imp_frame.set_index("feature")["importance"])

    st.markdown("**Hybrid fit ranker weights**")
    weight_rows = [
        {
            "feature": key,
            "default_weight": evaluation.get("default_weights_raw", {}).get(key),
            "normalized_weight": (evaluation.get("default_weights") or {}).get(key),
            "current_weight": st.session_state.weights.get(key),
        }
        for key in WEIGHT_KEYS
    ]
    st.dataframe(pd.DataFrame(weight_rows), hide_index=True, use_container_width=True)
    st.caption("Fit scores are transparent hybrid scores, not admission probabilities.")

    st.markdown("**Extraction confidence model**")
    summary = st.session_state.ml_summary or {}
    st.caption(
        f"Confidence model artifact available: {evaluation.get('artifact_available')}. "
        "Classes: High Confidence / Verify Manually / Stale Cycle."
    )
    feedback = summary.get("feedback") if isinstance(summary, dict) else None
    if isinstance(feedback, dict) and feedback.get("labeled_count") is not None:
        st.caption(
            f"Feedback re-ranker: fitted={feedback.get('fitted')} "
            f"alpha={feedback.get('alpha')} labeled={feedback.get('labeled_count')} "
            f"({feedback.get('positive_count')} positive, "
            f"{feedback.get('negative_count')} negative)"
        )
    if st.button("Reclassify extraction confidence", disabled=not st.session_state.workspace_id):
        try:
            result = api_request(
                "POST", f"/api/workspaces/{st.session_state.workspace_id}/ml/confidence"
            )
            st.toast(f"Reclassified {result.get('updated', 0)} programs.")
            _refresh_programs()
            _refresh_summary()
            st.rerun()
        except ApiError as exc:
            st.error(str(exc))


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
            _refresh_summary()
        except ApiError as exc:
            st.error(str(exc))

    workspace_tab, risk_tab, eval_tab = st.tabs(["Workspace", "Deadline Risk", "ML Evaluation"])
    with workspace_tab:
        chat_col, sheet_col = st.columns([2, 3])
        with chat_col:
            render_chat()
            render_trace()
        with sheet_col:
            render_sheet()
    with risk_tab:
        render_risk()
    with eval_tab:
        render_evaluation()


if __name__ == "__main__":
    main()
