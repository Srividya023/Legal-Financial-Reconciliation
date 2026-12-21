"""Streamlit dashboard for the Legal Financial Data Reconciliation Tool.

Run the API first:   uvicorn api:app
Then the dashboard:  streamlit run app.py

Every number shown here comes from the FastAPI responses; nothing is
calculated or hardcoded in the frontend. The theme lives in
.streamlit/config.toml; the CSS below only styles the custom HTML
components (header, KPI cards, comparison tables).
"""

import html
from datetime import datetime
from decimal import Decimal

import altair as alt
import pandas as pd
import requests
import streamlit as st

API_URL = "http://127.0.0.1:8000"
TIMEOUT_SECONDS = 30

SOURCE_LABEL = "SurePoint"
TARGET_LABEL = "Aderant"

# Mocha palette (kept in sync with .streamlit/config.toml)
CARD = "#FFFCF8"
TEXT = "#30241F"
TEXT_MUTED = "#806E63"
PRIMARY = "#594235"
ACCENT = "#A68A76"
BORDER = "#DDD0C5"
BAR_LIGHT = "#C9B3A3"  # lightest bar shade; darkest is PRIMARY

TOTAL_LABELS = {
    "billable_hours": "Billable hours",
    "recorded_fees": "Recorded fees",
    "write_down": "Write-down",
    "disbursements": "Disbursements",
    "invoice_amount": "Invoice amount",
    "amount_paid": "Amount paid",
    "outstanding_balance": "Outstanding balance",
}

MONEY_FIELDS = {
    "hourly_rate", "recorded_fees", "write_down", "disbursements",
    "invoice_amount", "amount_paid", "outstanding_balance",
}

# Plain-language explanation for invoices that have no field-level comparison
PRESENCE_NOTES = {
    "missing_invoice": f"This invoice exists in {SOURCE_LABEL} but was not found in {TARGET_LABEL}.",
    "extra_invoice": f"This invoice exists in {TARGET_LABEL} but has no matching record in {SOURCE_LABEL}.",
    "duplicate_invoice": (
        "This invoice ID appears more than once, so its records were not compared field by field "
        "and it is not counted as a match. Raw totals include every duplicate row."
    ),
}

STYLES = f"""
<style>
.block-container {{ padding-top: 3.6rem; max-width: 1240px; }}

/* Header */
.app-title {{
    font-family: "Source Serif", Georgia, serif;
    font-size: 1.85rem; font-weight: 500; color: {TEXT};
    text-align: center; margin: 0; letter-spacing: 0.01em; line-height: 1.25;
}}
.app-subtitle {{
    text-align: center; color: {TEXT_MUTED}; font-size: 0.95rem;
    margin: 0.25rem 0 0.7rem; letter-spacing: 0.04em;
}}
.status-row {{
    display: flex; justify-content: center; flex-wrap: wrap; gap: 0.5rem 1.25rem;
    font-size: 0.8rem; color: {TEXT_MUTED};
}}
.status-item {{ display: inline-flex; align-items: center; gap: 0.4rem; }}
.dot {{ width: 7px; height: 7px; border-radius: 50%; display: inline-block; }}
.dot-ok {{ background: #6E8B63; }}
.dot-bad {{ background: #A65A48; }}
.dot-idle {{ background: {ACCENT}; }}
.badge {{
    border: 1px solid {BORDER}; border-radius: 999px; padding: 0.05rem 0.6rem;
    font-size: 0.72rem; letter-spacing: 0.06em; text-transform: uppercase; color: {TEXT_MUTED};
    background: {CARD};
}}

/* Section labels and snapshot line */
.eyebrow {{
    font-size: 0.75rem; letter-spacing: 0.08em; text-transform: uppercase;
    color: {TEXT_MUTED}; margin: 0.4rem 0 0.6rem;
}}
.eyebrow strong {{ color: {TEXT}; font-weight: 600; letter-spacing: 0.02em; }}

/* KPI cards */
.kpi-grid {{
    display: grid; grid-template-columns: repeat(4, 1fr);
    gap: 1rem; margin-bottom: 1.4rem;
}}
/* 4 → 2 → 1 columns, never an orphaned card */
@media (max-width: 1000px) {{ .kpi-grid {{ grid-template-columns: repeat(2, 1fr); }} }}
@media (max-width: 560px) {{ .kpi-grid {{ grid-template-columns: 1fr; }} }}
.kpi-card, .panel {{
    background: {CARD}; border: 1px solid {BORDER}; border-radius: 12px;
    box-shadow: 0 1px 2px rgba(48, 36, 31, 0.04), 0 4px 14px rgba(48, 36, 31, 0.05);
}}
.kpi-card {{ padding: 1.1rem 1.25rem; }}
.kpi-label {{ font-size: 0.78rem; color: {TEXT_MUTED}; letter-spacing: 0.04em; }}
.kpi-value {{
    font-family: "Source Serif", Georgia, serif;
    font-size: 2rem; color: {TEXT}; line-height: 1.2; margin-top: 0.35rem;
    font-variant-numeric: tabular-nums;
}}
.kpi-note {{ font-size: 0.75rem; color: {TEXT_MUTED}; margin-top: 0.25rem; }}
/* Inset shadow instead of a thicker border, so all cards stay the same height */
.kpi-card.emphasis {{
    box-shadow: inset 0 3px 0 {PRIMARY}, 0 1px 2px rgba(48, 36, 31, 0.04), 0 4px 14px rgba(48, 36, 31, 0.05);
}}

/* Panels and HTML tables */
.panel {{ padding: 0.4rem 0.2rem; overflow-x: auto; }}
/* Reset Streamlit's default markdown table borders so only row rules remain */
.data-table, .data-table th, .data-table td {{ border: none; }}
.data-table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; margin: 0; }}
.data-table th {{
    text-align: left; font-weight: 600; font-size: 0.75rem; letter-spacing: 0.05em;
    text-transform: uppercase; color: {TEXT_MUTED}; padding: 0.7rem 1rem;
    border-bottom: 1px solid {BORDER};
}}
.data-table td {{
    padding: 0.7rem 1rem; border-bottom: 1px solid #EFE6DD; color: {TEXT};
    font-variant-numeric: tabular-nums;
}}
.data-table tr:last-child td {{ border-bottom: none; }}
.data-table .num {{ text-align: right; white-space: nowrap; }}
.data-table th.num {{ text-align: right; }}

/* Variance pills: sign, color and tint together, so color is never the only cue */
.variance {{ display: inline-block; padding: 0.1rem 0.55rem; border-radius: 6px; font-weight: 600; }}
.variance.up {{ color: #3E5638; background: #E9EEE4; }}
.variance.down {{ color: #7E3A2C; background: #F6E7E2; }}
.variance.zero {{ color: {TEXT_MUTED}; background: #F1EBE5; font-weight: 500; }}

/* Invoice comparison */
.diff-row td {{ background: #F8EFE6; }}
.diff-row td:first-child {{ box-shadow: inset 3px 0 0 {ACCENT}; }}
.diff-row .value {{ font-weight: 600; }}
.tag {{
    display: inline-block; margin-left: 0.5rem; padding: 0 0.45rem; border-radius: 4px;
    font-size: 0.68rem; letter-spacing: 0.05em; text-transform: uppercase;
    border: 1px solid {ACCENT}; color: {PRIMARY};
}}
.tag.quiet {{ border-color: {BORDER}; color: {TEXT_MUTED}; }}
.side-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 1rem; }}
.side-card {{ padding: 1rem 1.2rem; }}
.side-card h4 {{
    margin: 0 0 0.5rem; font-size: 0.78rem; letter-spacing: 0.06em; text-transform: uppercase;
    color: {TEXT_MUTED}; font-family: inherit; font-weight: 600; padding: 0;
}}
.side-card .big {{ font-size: 1.05rem; color: {TEXT}; }}
.side-card .absent {{ color: {TEXT_MUTED}; font-style: italic; }}
.note {{ color: {TEXT_MUTED}; font-size: 0.85rem; margin: 0.8rem 0 0; }}
.presence-note {{ margin-top: 1rem; }}
.meta-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 0.8rem; margin: 0.4rem 0 1rem; }}
.meta-item .k {{ font-size: 0.72rem; letter-spacing: 0.06em; text-transform: uppercase; color: {TEXT_MUTED}; }}
.meta-item .v {{ font-size: 0.95rem; color: {TEXT}; margin-top: 0.15rem; }}

/* Softer filter chips than the default solid primary color */
[data-testid="stMultiSelectTagsContainer"] [data-tag] {{
    background: #EADFD5 !important; color: {TEXT} !important; border: 1px solid {BORDER};
}}
[data-testid="stMultiSelectTagsContainer"] [data-tag] * {{ color: {TEXT} !important; }}

/* Tabs */
.stTabs [data-baseweb="tab-list"] {{ gap: 1.6rem; border-bottom: 1px solid {BORDER}; }}
.stTabs [data-baseweb="tab"] {{ font-size: 0.95rem; padding: 0.6rem 0.1rem; }}

.footer {{ text-align: center; color: {TEXT_MUTED}; font-size: 0.75rem; margin-top: 2.5rem; }}
</style>
"""


# ---------------------------------------------------------------------------
# API access
# ---------------------------------------------------------------------------

def call_api(method, path):
    """Call the API. Returns (status_code, body) or (None, error message)."""
    try:
        response = requests.request(method, f"{API_URL}{path}", timeout=TIMEOUT_SECONDS)
    except requests.ConnectionError:
        return None, f"Cannot connect to the API at {API_URL}. Is it running?"
    except requests.Timeout:
        return None, f"The API did not respond within {TIMEOUT_SECONDS} seconds."
    except requests.RequestException as error:
        return None, f"Request failed: {error}"

    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, {"detail": response.text}


def error_detail(body):
    """Pull a readable message out of a FastAPI error body."""
    detail = body.get("detail", body) if isinstance(body, dict) else body
    if isinstance(detail, dict):
        return detail.get("message", str(detail))
    return str(detail)


def fetch_status():
    """Check backend health and validation. Returns a dict describing both."""
    status = {"connected": False, "health_error": None, "validation": None, "validation_error": None}

    code, body = call_api("GET", "/health")
    if code != 200:
        status["health_error"] = body if code is None else f"Backend unavailable ({code}): {error_detail(body)}"
        return status
    status["connected"] = True

    code, body = call_api("GET", "/validation")
    if code == 200:
        status["validation"] = body
    else:
        status["validation_error"] = body if code is None else error_detail(body)
    return status


def run_reconciliation():
    """POST /reconcile. On any failure the previous result is cleared, so stale
    numbers are never shown as current."""
    code, body = call_api("POST", "/reconcile")
    if code == 200:
        st.session_state["result"] = body
        st.session_state["ran_at"] = datetime.now().strftime("%d %b %Y, %H:%M:%S")
        st.session_state.pop("error", None)
        return

    st.session_state.pop("result", None)
    st.session_state.pop("ran_at", None)
    if code is None:
        st.session_state["error"] = body
    elif code == 409:
        problems = body["detail"].get("problems", [])
        st.session_state["error"] = "The two systems are not comparable: " + "; ".join(problems)
    elif code == 422:
        st.session_state["error"] = (
            "Validation failed, so reconciliation was not run. "
            "See the validation failures under Connection and validation details."
        )
    else:
        st.session_state["error"] = f"Reconciliation failed ({code}): {error_detail(body)}"


# ---------------------------------------------------------------------------
# Formatting helpers (display only; values arrive as exact decimal strings)
# ---------------------------------------------------------------------------

def esc(value):
    """Escape any API-provided value before it goes into HTML."""
    return html.escape(str(value))


def format_total(column, value):
    number = Decimal(value)
    if column == "billable_hours":
        return f"{number:,.1f} h"
    return f"${number:,.2f}"


def format_variance(column, value):
    number = Decimal(value)
    sign = "+" if number > 0 else "−" if number < 0 else ""
    magnitude = abs(number)
    if column == "billable_hours":
        return f"{sign}{magnitude:,.1f} h"
    return f"{sign}${magnitude:,.2f}"


def variance_class(value):
    number = Decimal(value)
    return "up" if number > 0 else "down" if number < 0 else "zero"


def format_field_value(field, value):
    """Format a changed-field value for display: money gets $ and separators."""
    if value is None:
        return "—"
    if field in MONEY_FIELDS:
        return f"${Decimal(value):,.2f}"
    if field == "billable_hours":
        return f"{Decimal(value):,.1f} h"
    return str(value)


def format_amounts(amounts):
    return ", ".join(f"${Decimal(a):,.2f}" for a in amounts)


def readable(name):
    """'billable_hours_mismatch' -> 'Billable hours mismatch'"""
    return name.replace("_", " ").capitalize() if name else ""


# ---------------------------------------------------------------------------
# Data shaping for tables, chart and download
# ---------------------------------------------------------------------------

def issues_table(issues):
    return pd.DataFrame(
        [
            {
                "Invoice ID": issue["invoice_id"],
                "Issue type": readable(issue["issue_type"]),
                "Primary field": readable(issue["primary_field"]),
                f"{SOURCE_LABEL} rows": issue["source_row_count"],
                f"{TARGET_LABEL} rows": issue["target_row_count"],
                "Differing fields": ", ".join(readable(f) for f in issue["changed_fields"]),
            }
            for issue in issues
        ],
        columns=[
            "Invoice ID", "Issue type", "Primary field",
            f"{SOURCE_LABEL} rows", f"{TARGET_LABEL} rows", "Differing fields",
        ],
    )


def report_rows(issues):
    """One CSV row per differing field; invoices without field changes get one row."""
    rows = []
    for issue in issues:
        base = {
            "invoice_id": issue["invoice_id"],
            "issue_type": issue["issue_type"],
            "primary_field": issue["primary_field"] or "",
            "source_row_count": issue["source_row_count"],
            "target_row_count": issue["target_row_count"],
            "source_invoice_amounts": "; ".join(issue["source_invoice_amounts"]),
            "target_invoice_amounts": "; ".join(issue["target_invoice_amounts"]),
        }
        if not issue["changed_fields"]:
            rows.append({**base, "field": "", "source_value": "", "target_value": ""})
        for field, values in issue["changed_fields"].items():
            rows.append({
                **base,
                "field": field,
                "source_value": values["source"],
                "target_value": values["target"],
            })
    return pd.DataFrame(rows)


def issue_type_chart(counts_by_type):
    """Horizontal bars, one per issue type, shaded light-to-dark mocha by count."""
    data = pd.DataFrame(
        [{"Issue type": readable(k), "Invoices": v} for k, v in counts_by_type.items()]
    )
    max_count = int(data["Invoices"].max())

    bars = alt.Chart(data).mark_bar(
        cornerRadiusTopRight=4, cornerRadiusBottomRight=4, size=20
    ).encode(
        x=alt.X(
            "Invoices:Q",
            title="Invoices",
            scale=alt.Scale(domain=[0, max_count + 1], nice=False),
            axis=alt.Axis(
                values=list(range(0, max_count + 2)),  # integer ticks only
                format="d", grid=True, gridColor="#EDE4DB", domain=False,
                tickColor=BORDER, labelColor=TEXT_MUTED, titleColor=TEXT_MUTED,
                titleFontWeight="normal",
            ),
        ),
        y=alt.Y(
            "Issue type:N",
            sort="-x",
            title=None,
            axis=alt.Axis(
                labelLimit=0,  # never truncate category labels
                labelColor=TEXT, labelFontSize=13, labelPadding=10,
                domain=False, ticks=False,
            ),
        ),
        color=alt.Color(
            "Invoices:Q",
            scale=alt.Scale(range=[BAR_LIGHT, PRIMARY], domain=[0, max_count]),
            legend=None,
        ),
        tooltip=[alt.Tooltip("Issue type:N"), alt.Tooltip("Invoices:Q", format="d")],
    )
    labels = bars.mark_text(align="left", dx=6, color=TEXT_MUTED, fontSize=12).encode(
        text=alt.Text("Invoices:Q", format="d"), color=alt.value(TEXT_MUTED)
    )
    return (
        (bars + labels)
        .properties(height=44 * len(data) + 30, background="transparent")
        .configure_view(strokeWidth=0)
        .configure_axis(labelFont="Source Sans Pro, sans-serif", titleFont="Source Sans Pro, sans-serif")
    )


# ---------------------------------------------------------------------------
# HTML components
# ---------------------------------------------------------------------------

def html_block(markup):
    st.markdown(markup, unsafe_allow_html=True)


def status_dot(ok):
    return "dot-ok" if ok is True else "dot-bad" if ok is False else "dot-idle"


def header_status_markup(status):
    """The discreet one-line status under the subtitle."""
    if status["connected"]:
        backend = (True, "Backend connected")
    else:
        backend = (False, "Backend offline")

    validation = status["validation"]
    if validation is None:
        check = (None, "Validation unavailable")
    elif validation["valid"]:
        rows = sum(t["row_count"] for t in validation["tables"].values())
        check = (True, f"Validation passed · {rows:,} records")
    else:
        failures = sum(t["failure_count"] for t in validation["tables"].values())
        check = (False, f"Validation failed · {failures:,} issues")

    if "result" in st.session_state:
        run = (True, f"Reconciled {st.session_state['ran_at']}")
    else:
        run = (None, "Not yet reconciled")

    items = "".join(
        f'<span class="status-item"><span class="dot {status_dot(ok)}"></span>{esc(text)}</span>'
        for ok, text in (backend, check, run)
    )
    return f'<div class="status-row">{items}<span class="badge">Synthetic data</span></div>'


def kpi_cards_markup(summary):
    cards = [
        (f"{SOURCE_LABEL} Records", summary["source_rows"],
         f"{summary['source_unique_invoice_ids']:,} unique invoice IDs", False),
        (f"{TARGET_LABEL} Records", summary["target_rows"],
         f"{summary['target_unique_invoice_ids']:,} unique invoice IDs", False),
        ("Matched Invoices", summary["matched_invoice_ids"],
         "Identical in both systems", False),
        ("Invoices with Discrepancies", summary["total_exception_invoice_ids"],
         f"{summary['affected_source_invoice_ids']:,} source · "
         f"{summary['unexpected_target_invoice_ids']:,} target only", True),
    ]
    body = "".join(
        f'<div class="kpi-card{" emphasis" if emphasis else ""}">'
        f'<div class="kpi-label">{esc(label)}</div>'
        f'<div class="kpi-value">{value:,}</div>'
        f'<div class="kpi-note">{esc(note)}</div></div>'
        for label, value, note, emphasis in cards
    )
    return f'<div class="kpi-grid">{body}</div>'


def financial_table_markup(summary):
    source = summary["source_raw_totals"]
    target = summary["target_raw_totals"]
    variance = summary["raw_variance_target_minus_source"]

    rows = "".join(
        f"<tr><td>{esc(label)}</td>"
        f'<td class="num">{format_total(column, source[column])}</td>'
        f'<td class="num">{format_total(column, target[column])}</td>'
        f'<td class="num"><span class="variance {variance_class(variance[column])}">'
        f"{format_variance(column, variance[column])}</span></td></tr>"
        for column, label in TOTAL_LABELS.items()
        if column in source
    )
    return (
        '<div class="panel"><table class="data-table">'
        f'<thead><tr><th>Measure</th><th class="num">{SOURCE_LABEL}</th>'
        f'<th class="num">{TARGET_LABEL}</th><th class="num">Variance</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )


def comparison_table_markup(issue):
    """Side-by-side field comparison. Differing fields are highlighted; invoice
    amount is added as a reference row when it did not change."""
    rows = []
    for field, values in issue["changed_fields"].items():
        tag = '<span class="tag">Primary</span>' if field == issue["primary_field"] else ""
        rows.append(
            f'<tr class="diff-row"><td>{esc(readable(field))}{tag}</td>'
            f'<td class="value">{esc(format_field_value(field, values["source"]))}</td>'
            f'<td class="value">{esc(format_field_value(field, values["target"]))}</td>'
            '<td><span class="tag">Differs</span></td></tr>'
        )

    if "invoice_amount" not in issue["changed_fields"]:
        rows.append(
            "<tr><td>Invoice amount</td>"
            f'<td>{esc(format_amounts(issue["source_invoice_amounts"]))}</td>'
            f'<td>{esc(format_amounts(issue["target_invoice_amounts"]))}</td>'
            '<td><span class="tag quiet">Matches</span></td></tr>'
        )

    return (
        '<div class="panel"><table class="data-table">'
        f"<thead><tr><th>Field</th><th>{SOURCE_LABEL}</th><th>{TARGET_LABEL}</th><th>Status</th></tr></thead>"
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def presence_cards_markup(issue):
    """For missing, extra and duplicate invoices: what each system holds."""
    def card(system, count, amounts):
        if count == 0:
            content = '<div class="big absent">Not present</div>'
        else:
            noun = "record" if count == 1 else "records"
            content = (
                f'<div class="big">{count} {noun}</div>'
                f'<div class="note">Invoice amount: {esc(format_amounts(amounts))}</div>'
            )
        return f'<div class="panel side-card"><h4>{system}</h4>{content}</div>'

    return (
        '<div class="side-grid">'
        + card(SOURCE_LABEL, issue["source_row_count"], issue["source_invoice_amounts"])
        + card(TARGET_LABEL, issue["target_row_count"], issue["target_invoice_amounts"])
        + "</div>"
        + f'<div class="note presence-note">{esc(PRESENCE_NOTES.get(issue["issue_type"], ""))}</div>'
    )


# ---------------------------------------------------------------------------
# Page sections
# ---------------------------------------------------------------------------

def show_header(status):
    # Left spacer, centered title, compact button on the right
    left, middle, right = st.columns([1, 2.6, 1], vertical_alignment="center")
    with middle:
        # A div rather than <h1>, so Streamlit's large heading styles don't apply
        html_block('<div class="app-title" role="heading" aria-level="1">Legal Financial Data Reconciliation</div>')
        html_block(f'<div class="app-subtitle">{SOURCE_LABEL} LMS to {TARGET_LABEL} Expert</div>')
    with right:
        clicked = st.button(
            "Run Reconciliation",
            type="primary",
            disabled=not status["connected"],
            help="Validate both datasets, then compare them invoice by invoice.",
            key="run_button",
        )
    return clicked


def show_status_details(status):
    """Collapsible technical details: API address, health and validation counts."""
    validation = status["validation"]
    # Open automatically only when something needs attention
    needs_attention = not status["connected"] or (validation is not None and not validation["valid"])

    with st.expander("Connection and validation details", expanded=needs_attention):
        st.markdown(f"**API endpoint:** `{API_URL}`")
        if not status["connected"]:
            st.error(status["health_error"])
            st.caption("Start the API with `uvicorn api:app`, then refresh this page.")
            return
        st.markdown("**Health:** `GET /health` responded OK")

        if validation is None:
            st.warning(f"Could not load validation results: {status['validation_error']}")
            return

        counts = pd.DataFrame(
            [
                {"Table": name, "Records": t["row_count"], "Validation failures": t["failure_count"]}
                for name, t in validation["tables"].items()
            ]
        )
        st.dataframe(counts, hide_index=True, width="stretch")

        failures = [
            {"Table": name, "Invoice ID": f["invoice_id"], "Field": f["field"], "Reason": f["reason"]}
            for name, t in validation["tables"].items()
            for f in t["failures"]
        ]
        if failures:
            st.markdown("**Validation failures**")
            st.dataframe(pd.DataFrame(failures), hide_index=True, width="stretch")


def show_overview(result):
    summary = result["summary"]
    html_block(
        f'<div class="eyebrow">Snapshot date &nbsp;<strong>{esc(", ".join(result["snapshot_dates"]))}</strong></div>'
    )
    html_block(kpi_cards_markup(summary))

    st.markdown("#### Discrepancies by type")
    if summary["counts_by_issue_type"]:
        with st.container(border=True):
            st.altair_chart(issue_type_chart(summary["counts_by_issue_type"]), width="stretch")
    else:
        st.info("No discrepancies found. Every invoice matched.")


def show_financials(summary):
    st.markdown("#### Financial comparison")
    html_block(financial_table_markup(summary))
    st.caption(
        f"Variance is {TARGET_LABEL} minus {SOURCE_LABEL}. Raw totals include duplicate rows. "
        "Hourly rate is excluded from aggregate totals because it is a rate, not an amount."
    )


def show_discrepancies(issues):
    if not issues:
        st.info("No discrepancies found. Every invoice matched.")
        return

    # Filters (keys keep their values across reruns and tab switches)
    issue_types = sorted({issue["issue_type"] for issue in issues})
    filter_left, filter_right = st.columns([2, 1])
    selected_types = filter_left.multiselect(
        "Issue type", issue_types, default=issue_types, format_func=readable, key="type_filter"
    )
    search = filter_right.text_input(
        "Search invoice ID", placeholder="e.g. 0082", key="invoice_search"
    )

    filtered = [
        issue for issue in issues
        if issue["issue_type"] in selected_types
        and search.strip().lower() in issue["invoice_id"].lower()
    ]

    count_col, download_col = st.columns([3, 1], vertical_alignment="center")
    count_col.caption(f"Showing {len(filtered)} of {len(issues)} invoices with discrepancies")
    download_col.download_button(
        "Download CSV report",
        data=report_rows(filtered).to_csv(index=False).encode("utf-8"),
        file_name="discrepancy_report.csv",
        mime="text/csv",
        disabled=not filtered,
        help="Exports the invoices currently shown, one row per differing field.",
        width="stretch",
        key="download_report",
    )
    st.dataframe(issues_table(filtered), hide_index=True, width="stretch")

    show_invoice_details(filtered)


def show_invoice_details(issues):
    st.markdown("#### Invoice details")
    if not issues:
        st.info("No invoices match the current filters.")
        return

    by_id = {issue["invoice_id"]: issue for issue in issues}
    invoice_id = st.selectbox(
        "Select an invoice",
        list(by_id),
        format_func=lambda i: f"{i}  ·  {readable(by_id[i]['issue_type'])}",
        key="selected_invoice",
    )
    issue = by_id[invoice_id]

    meta = [
        ("Invoice ID", issue["invoice_id"]),
        ("Issue type", readable(issue["issue_type"])),
        ("Primary field", readable(issue["primary_field"]) or "—"),
        ("Records", f"{SOURCE_LABEL} {issue['source_row_count']} · {TARGET_LABEL} {issue['target_row_count']}"),
    ]
    html_block(
        '<div class="meta-grid">'
        + "".join(
            f'<div class="meta-item"><div class="k">{esc(k)}</div><div class="v">{esc(v)}</div></div>'
            for k, v in meta
        )
        + "</div>"
    )

    if issue["changed_fields"]:
        html_block(comparison_table_markup(issue))
    else:
        html_block(presence_cards_markup(issue))


def show_footer():
    html_block(
        '<div class="footer">Synthetic demonstration data. '
        "All figures are produced by the reconciliation API.</div>"
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    st.set_page_config(page_title="Legal Financial Data Reconciliation", layout="wide")
    st.html(STYLES)

    status = fetch_status()

    # An offline backend means any earlier result can no longer be trusted as current
    if not status["connected"]:
        st.session_state.pop("result", None)
        st.session_state.pop("ran_at", None)

    # Fixed containers keep the layout stable across reruns
    header = st.container()
    messages = st.container()

    with header:
        clicked = show_header(status)

    if clicked:
        with messages, st.spinner("Validating data and reconciling invoices..."):
            run_reconciliation()

    with header:
        html_block(header_status_markup(status))
        show_status_details(status)

    with messages:
        if "error" in st.session_state:
            st.error(st.session_state["error"])

    result = st.session_state.get("result")
    if not result:
        if status["connected"]:
            st.info("Select **Run Reconciliation** to compare the two systems.")
        show_footer()
        return

    # Keyed tabs remember the active tab across reruns (filters, selections)
    overview, financials, discrepancies = st.tabs(
        ["Overview", "Financial Comparison", "Discrepancies"], key="active_tab", on_change="rerun"
    )
    with overview:
        show_overview(result)
    with financials:
        show_financials(result["summary"])
    with discrepancies:
        show_discrepancies(result["issues"])

    show_footer()


main()
