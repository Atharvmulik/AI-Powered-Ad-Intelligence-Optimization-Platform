"""Build analytics exports (CSV, Excel, PDF) from real database rows.

``build_export_document`` gathers the sections the user ticked in the export console, using the
same ``AnalyticsService`` methods the page uses so a download always matches the screen. The three
``render_*`` functions are pure (document in, bytes out) and safe to run in a worker thread.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, List, Optional, Sequence
from xml.sax.saxutils import escape

from sqlalchemy import text

from app.services.analytics_service import (
    AnalyticsService,
    DateRange,
    _fraud_flagged_sql,
    _percentage,
    _range_filter,
)

SECTION_CAMPAIGNS = "Campaign Performance Metrics"
SECTION_AUDIENCE = "Audience Demographic Data"
SECTION_FRAUD = "Fraud Detection Log (Detailed)"
SECTION_AI = "AI Forecasting & Trends"
ALL_SECTIONS: tuple[str, ...] = (SECTION_CAMPAIGNS, SECTION_AUDIENCE, SECTION_FRAUD, SECTION_AI)

FRAUD_LOG_LIMIT = 5000      # rows included in the fraud log
PDF_ROW_LIMIT = 200         # rows per table in the PDF (CSV/Excel carry everything)
DEFAULT_TREND_DAYS = 30     # daily CTR window when no date range is chosen

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass
class ExportTable:
    title: str
    headers: List[str]
    rows: List[List[Any]]
    note: Optional[str] = None


@dataclass
class ExportDocument:
    title: str
    generated_at: datetime
    range_label: str
    tables: List[ExportTable]


def validate_sections(sections: Optional[Sequence[str]]) -> List[str]:
    """Return the requested sections in canonical order; None/empty means all of them."""
    if not sections:
        return list(ALL_SECTIONS)
    unknown = [name for name in sections if name not in ALL_SECTIONS]
    if unknown:
        raise ValueError(f"Unknown export section(s): {', '.join(unknown)}")
    return [name for name in ALL_SECTIONS if name in sections]


def _timestamp(value: Any) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S") if isinstance(value, datetime) else str(value or "")


async def build_export_document(
    service: AnalyticsService,
    sections: Optional[Sequence[str]],
    date_range: Optional[DateRange],
) -> ExportDocument:
    """Collect every requested section for the optional date range."""
    wanted = validate_sections(sections)
    tables: List[ExportTable] = []

    if SECTION_CAMPAIGNS in wanted:
        campaigns = (await service.get_campaign_performance(date_range)).campaigns
        tables.append(
            ExportTable(
                "Campaign Performance",
                ["Campaign", "Advertiser", "Raw clicks", "Fraud-filtered clicks", "Effective CTR (%)", "Spend", "ROAS", "Status"],
                [
                    [c.campaign_name, c.advertiser, c.raw_clicks, c.fraud_filtered, c.effective_ctr, c.spend, c.roas, c.status]
                    for c in campaigns
                ],
                note="Spend and ROAS are campaign lifetime figures; clicks and CTR follow the selected period.",
            )
        )

    if SECTION_AUDIENCE in wanted:
        devices = await service.get_device_split()
        interests = await service.get_user_interests()
        channels = await service.get_click_distribution(date_range)
        tables.append(
            ExportTable(
                "Audience Devices",
                ["Device", "Share (%)"],
                [["Desktop", devices.desktop], ["Mobile", devices.mobile], ["Tablet", devices.tablet]],
            )
        )
        tables.append(
            ExportTable("Audience Interests", ["Interest", "Share (%)"], [[i.category, i.percentage] for i in interests.interests])
        )
        tables.append(
            ExportTable(
                "Click Distribution by Channel",
                ["Channel", "Clicks", "Share (%)"],
                [[c.label, c.clicks, c.percentage] for c in channels.channels],
            )
        )

    if SECTION_FRAUD in wanted:
        range_sql, params = _range_filter("timestamp", date_range)
        result = await service.db.execute(
            text(
                f"""
                SELECT timestamp, user_id, ip_address, fraud_score, fraud_category, status, severity
                FROM fraud_events
                WHERE 1 = 1 {range_sql}
                ORDER BY timestamp DESC
                LIMIT {FRAUD_LOG_LIMIT + 1}
                """
            ),
            params,
        )
        rows = result.mappings().all()
        truncated = len(rows) > FRAUD_LOG_LIMIT
        tables.append(
            ExportTable(
                "Fraud Detection Log",
                ["Timestamp (UTC)", "User", "IP address", "Fraud score", "Category", "Status", "Severity"],
                [
                    [_timestamp(r["timestamp"]), r["user_id"], r["ip_address"], round(float(r["fraud_score"]), 4),
                     r["fraud_category"], r["status"], r["severity"]]
                    for r in rows[:FRAUD_LOG_LIMIT]
                ],
                note=f"Limited to the most recent {FRAUD_LOG_LIMIT:,} events." if truncated else None,
            )
        )

    if SECTION_AI in wanted:
        growth = await service.get_ai_growth_prediction()
        performance = await service.get_model_performance()
        tables.append(
            ExportTable(
                "AI Forecast Summary",
                ["Metric", "Value"],
                [
                    ["Calibration accuracy (%)", growth.prediction_accuracy],
                    ["Projected next-day CTR change (%)", growth.growth_forecast],
                    ["Forecast fit R-squared (%)", growth.confidence],
                    ["Avg click probability", growth.click_probability],
                    ["Avg fraud probability", growth.fraud_probability],
                    ["Avg recommendation score", growth.recommendation_score],
                    ["Model version", growth.model_version],
                ],
            )
        )
        tables.append(
            ExportTable(
                f"CTR Model Quality (last {performance.window_hours}h)",
                ["Metric", "Value"],
                [
                    ["Events measured", performance.sample_size],
                    ["AUC", performance.auc],
                    ["Brier skill", performance.brier_skill],
                    ["Mean predicted click rate", performance.mean_predicted],
                    ["Actual click rate", performance.actual_rate],
                    ["Inference latency p50 (ms)", performance.latency.p50_ms],
                    ["Inference latency p95 (ms)", performance.latency.p95_ms],
                ],
            )
        )
        window = (
            "AND ce.timestamp >= CAST(:range_start AS TIMESTAMPTZ) AND ce.timestamp < CAST(:range_end AS TIMESTAMPTZ)"
            if date_range
            else f"AND ce.timestamp >= NOW() - INTERVAL '{DEFAULT_TREND_DAYS} days'"
        )
        trend_params = {"range_start": date_range.start, "range_end": date_range.end} if date_range else {}
        trend = (
            await service.db.execute(
                text(
                    f"""
                    SELECT date_trunc('day', ce.timestamp)::date                AS day,
                           COUNT(*) FILTER (WHERE NOT ce.clicked)               AS impressions,
                           COUNT(*) FILTER (WHERE ce.clicked)                   AS clicks,
                           COALESCE(SUM(CASE WHEN ce.clicked AND NOT {_fraud_flagged_sql("ce")}
                                             THEN 1 ELSE 0 END), 0)             AS effective_clicks
                    FROM click_events ce
                    WHERE 1 = 1 {window}
                    GROUP BY 1
                    ORDER BY 1
                    """
                ),
                trend_params,
            )
        ).mappings().all()
        tables.append(
            ExportTable(
                "Daily CTR Trend",
                ["Day", "Impressions", "Clicks", "Effective CTR (%)", "Raw CTR (%)"],
                [
                    [str(r["day"]), int(r["impressions"]), int(r["clicks"]),
                     _percentage(r["effective_clicks"], r["impressions"]), _percentage(r["clicks"], r["impressions"])]
                    for r in trend
                ],
            )
        )

    return ExportDocument(
        title="Ad Intelligence Analytics Export",
        generated_at=datetime.now(timezone.utc),
        range_label=date_range.label() if date_range else "All available data",
        tables=tables,
    )


# ── renderers ────────────────────────────────────────────────────────────────

def _safe_cell(value: Any) -> Any:
    """Stop spreadsheet apps from treating text such as '=SUM(...)' as a formula."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _meta_rows(doc: ExportDocument) -> List[List[str]]:
    return [
        ["Generated (UTC)", doc.generated_at.strftime("%Y-%m-%d %H:%M:%S")],
        ["Period", doc.range_label],
    ]


def render_csv(doc: ExportDocument) -> bytes:
    """One CSV: a header block, then each table preceded by its title."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([doc.title])
    writer.writerows(_meta_rows(doc))
    for table in doc.tables:
        writer.writerow([])
        writer.writerow([table.title])
        writer.writerow(table.headers)
        for row in table.rows:
            writer.writerow([_safe_cell(cell) for cell in row])
        if table.note:
            writer.writerow([table.note])
    return buffer.getvalue().encode("utf-8-sig")  # BOM so Excel opens it as UTF-8


def render_xlsx(doc: ExportDocument) -> bytes:
    """A workbook with a summary sheet and one sheet per table."""
    import re

    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    summary.append([doc.title])
    summary["A1"].font = Font(bold=True, size=14)
    for row in _meta_rows(doc):
        summary.append(row)
    summary.append([])
    summary.append(["Sheet", "Rows"])
    summary[f"A{summary.max_row}"].font = Font(bold=True)
    summary[f"B{summary.max_row}"].font = Font(bold=True)

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="4F46E5")
    used_names = {"Summary"}
    for table in doc.tables:
        base = re.sub(r"[\[\]:*?/\\]", " ", table.title).strip()[:31] or "Sheet"
        name, suffix = base, 2
        while name in used_names:
            tail = f" {suffix}"
            name = base[: 31 - len(tail)] + tail
            suffix += 1
        used_names.add(name)
        sheet = workbook.create_sheet(name)
        sheet.append(table.headers)
        for cell in sheet[1]:
            cell.font = header_font
            cell.fill = header_fill
        for row in table.rows:
            sheet.append([_safe_cell(cell) for cell in row])
        if table.note:
            sheet.append([])
            sheet.append([table.note])
        sheet.freeze_panes = "A2"
        for index, header in enumerate(table.headers, start=1):
            longest = max([len(str(header))] + [len(str(row[index - 1])) for row in table.rows if index - 1 < len(row)])
            sheet.column_dimensions[get_column_letter(index)].width = min(max(12, longest + 2), 60)
        summary.append([name, len(table.rows)])
    summary.column_dimensions["A"].width = 34
    summary.column_dimensions["B"].width = 28

    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def render_pdf(doc: ExportDocument) -> bytes:
    """A landscape A4 report; long tables are shortened (CSV/Excel carry every row)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    cell_style = styles["BodyText"].clone("cell", fontSize=7.5, leading=9)
    head_style = styles["BodyText"].clone("head", fontSize=7.5, leading=9, textColor=colors.white, fontName="Helvetica-Bold")

    def cell(value: Any, style: Any) -> Paragraph:
        return Paragraph(escape("" if value is None else str(value)), style)

    output = io.BytesIO()
    pdf = SimpleDocTemplate(output, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title=doc.title)
    story: list = [Paragraph(escape(doc.title), styles["Title"])]
    for label, value in _meta_rows(doc):
        story.append(Paragraph(f"<b>{escape(label)}:</b> {escape(value)}", styles["Normal"]))
    story.append(Spacer(1, 6 * mm))

    for table in doc.tables:
        story.append(Paragraph(escape(table.title), styles["Heading2"]))
        shown = table.rows[:PDF_ROW_LIMIT]
        if not shown:
            story.append(Paragraph("No data for this period.", styles["Italic"]))
        else:
            data = [[cell(h, head_style) for h in table.headers]] + [[cell(v, cell_style) for v in row] for row in shown]
            grid = Table(data, repeatRows=1)
            grid.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4F46E5")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F4F6")]),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#D1D5DB")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            story.append(grid)
        if len(table.rows) > PDF_ROW_LIMIT:
            story.append(Paragraph(
                f"Showing the first {PDF_ROW_LIMIT} of {len(table.rows):,} rows. Export CSV or Excel for every row.",
                styles["Italic"],
            ))
        if table.note:
            story.append(Paragraph(escape(table.note), styles["Italic"]))
        story.append(Spacer(1, 6 * mm))

    pdf.build(story)
    return output.getvalue()