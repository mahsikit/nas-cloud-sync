"""
notify.py — Gmail SMTP notifications.

Sends one summary email per run via smtp.gmail.com:587 (STARTTLS).
Requires a Gmail App Password — generated at myaccount.google.com/apppasswords
(no Workspace admin needed, works with any personal Gmail).
"""

from __future__ import annotations

import logging
import smtplib
from dataclasses import dataclass
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

log = logging.getLogger(__name__)


@dataclass
class FileSummaryRow:
    name: str
    subfolder: str
    action: str          # New / Updated / Unchanged / Failed
    size_bytes: int
    drive_link: str
    error_reason: str = ""


def _fmt_size(size_bytes: int) -> str:
    if size_bytes >= 1_073_741_824:
        return f"{size_bytes / 1_073_741_824:.2f} GB"
    if size_bytes >= 1_048_576:
        return f"{size_bytes / 1_048_576:.2f} MB"
    if size_bytes >= 1_024:
        return f"{size_bytes / 1_024:.1f} KB"
    return f"{size_bytes} B"


def _action_badge(action: str) -> str:
    colors = {
        "New": "#1a73e8",
        "Updated": "#e37400",
        "Unchanged": "#5f6368",
        "Failed": "#d93025",
    }
    color = colors.get(action, "#5f6368")
    return (
        f'<span style="background:{color};color:#fff;padding:2px 8px;'
        f'border-radius:4px;font-size:11px;font-weight:600">{action}</span>'
    )


def send_run_summary(
    smtp_user: str,
    smtp_app_password: str,
    recipients: list[str],
    run_timestamp: str,
    all_files: list[FileSummaryRow],
) -> bool:
    """
    Send one summary email per sync run via Gmail SMTP.
    - Top 10 files by size shown in detail
    - Remaining files shown as a count + total size summary
    - Failed files listed separately at the bottom
    """
    if not recipients:
        log.warning("No ALERT_RECIPIENTS configured — skipping summary email.")
        return False

    new_files    = [f for f in all_files if f.action == "New"]
    updated      = [f for f in all_files if f.action == "Updated"]
    unchanged    = [f for f in all_files if f.action == "Unchanged"]
    failed       = [f for f in all_files if f.action == "Failed"]
    active_files = [f for f in all_files if f.action in ("New", "Updated")]

    total_count   = len(all_files)
    total_size    = sum(f.size_bytes for f in all_files)
    synced_size   = sum(f.size_bytes for f in active_files)

    status_word = "with ERRORS" if failed else "SUCCESS"
    subject = (
        f"[NAS Sync] {status_word} — {run_timestamp} | "
        f"New: {len(new_files)}  Updated: {len(updated)}  Failed: {len(failed)}"
    )

    # Sort all files by size descending for top-10 display
    sorted_files = sorted(all_files, key=lambda f: f.size_bytes, reverse=True)
    top10 = sorted_files[:10]
    rest  = sorted_files[10:]

    # ── Top-10 table ──────────────────────────────────────────────────────────
    def file_row(f: FileSummaryRow) -> str:
        link = (
            f'<a href="{f.drive_link}" style="color:#1a73e8">Open</a>'
            if f.drive_link else "—"
        )
        return (
            f"<tr>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #e0e0e0'>{f.name}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #e0e0e0;color:#5f6368'>{f.subfolder or '/'}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #e0e0e0'>{_action_badge(f.action)}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #e0e0e0;text-align:right'>{_fmt_size(f.size_bytes)}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #e0e0e0;text-align:center'>{link}</td>"
            f"</tr>"
        )

    top10_rows = "".join(file_row(f) for f in top10)

    rest_section = ""
    if rest:
        rest_size = sum(f.size_bytes for f in rest)
        rest_new  = sum(1 for f in rest if f.action == "New")
        rest_upd  = sum(1 for f in rest if f.action == "Updated")
        rest_unch = sum(1 for f in rest if f.action == "Unchanged")
        rest_fail = sum(1 for f in rest if f.action == "Failed")
        rest_section = f"""
        <p style="color:#5f6368;font-size:13px;margin-top:8px">
          <b>+ {len(rest)} more files</b> ({_fmt_size(rest_size)} total) —
          New: {rest_new} &nbsp;|&nbsp; Updated: {rest_upd} &nbsp;|&nbsp;
          Unchanged: {rest_unch} &nbsp;|&nbsp; Failed: {rest_fail}
        </p>"""

    # ── Failed section ────────────────────────────────────────────────────────
    failed_section = ""
    if failed:
        failed_rows = "".join(
            f"<tr>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #fce8e6;color:#d93025'>{f.name}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #fce8e6;color:#5f6368'>{f.subfolder or '/'}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #fce8e6;font-family:monospace;font-size:12px'>{f.error_reason}</td>"
            f"</tr>"
            for f in failed
        )
        failed_section = f"""
        <h3 style="color:#d93025;margin-top:32px">Failed Uploads ({len(failed)})</h3>
        <table style="border-collapse:collapse;width:100%;font-size:13px;background:#fff8f7">
          <thead><tr style="background:#fce8e6">
            <th style="padding:8px 10px;text-align:left">File</th>
            <th style="padding:8px 10px;text-align:left">Subfolder</th>
            <th style="padding:8px 10px;text-align:left">Error</th>
          </tr></thead>
          <tbody>{failed_rows}</tbody>
        </table>"""

    body = f"""
    <div style="font-family:Arial,sans-serif;max-width:860px;margin:0 auto;color:#202124">
      <h2 style="border-bottom:3px solid #1a73e8;padding-bottom:8px">
        NAS → Google Drive Sync Report
      </h2>
      <p style="color:#5f6368">Run: <b>{run_timestamp}</b></p>

      <table style="border-collapse:collapse;width:100%;font-size:14px;margin-bottom:24px">
        <tr>
          <td style="padding:12px 20px;background:#e8f0fe;border-radius:8px;text-align:center">
            <div style="font-size:28px;font-weight:700;color:#1a73e8">{total_count}</div>
            <div style="color:#5f6368">Total Files</div>
          </td>
          <td style="width:12px"></td>
          <td style="padding:12px 20px;background:#e6f4ea;border-radius:8px;text-align:center">
            <div style="font-size:28px;font-weight:700;color:#137333">{len(new_files)}</div>
            <div style="color:#5f6368">New</div>
          </td>
          <td style="width:12px"></td>
          <td style="padding:12px 20px;background:#fef7e0;border-radius:8px;text-align:center">
            <div style="font-size:28px;font-weight:700;color:#e37400">{len(updated)}</div>
            <div style="color:#5f6368">Updated</div>
          </td>
          <td style="width:12px"></td>
          <td style="padding:12px 20px;background:#f1f3f4;border-radius:8px;text-align:center">
            <div style="font-size:28px;font-weight:700;color:#5f6368">{len(unchanged)}</div>
            <div style="color:#5f6368">Unchanged</div>
          </td>
          <td style="width:12px"></td>
          <td style="padding:12px 20px;background:#fce8e6;border-radius:8px;text-align:center">
            <div style="font-size:28px;font-weight:700;color:#d93025">{len(failed)}</div>
            <div style="color:#5f6368">Failed</div>
          </td>
          <td style="width:12px"></td>
          <td style="padding:12px 20px;background:#f1f3f4;border-radius:8px;text-align:center">
            <div style="font-size:28px;font-weight:700;color:#202124">{_fmt_size(total_size)}</div>
            <div style="color:#5f6368">Total Size</div>
          </td>
          <td style="width:12px"></td>
          <td style="padding:12px 20px;background:#e8f0fe;border-radius:8px;text-align:center">
            <div style="font-size:28px;font-weight:700;color:#1a73e8">{_fmt_size(synced_size)}</div>
            <div style="color:#5f6368">Synced Size</div>
          </td>
        </tr>
      </table>

      <h3 style="margin-bottom:4px">Top 10 Files by Size</h3>
      <table style="border-collapse:collapse;width:100%;font-size:13px">
        <thead>
          <tr style="background:#f1f3f4">
            <th style="padding:8px 10px;text-align:left">File Name</th>
            <th style="padding:8px 10px;text-align:left">Subfolder</th>
            <th style="padding:8px 10px;text-align:left">Status</th>
            <th style="padding:8px 10px;text-align:right">Size</th>
            <th style="padding:8px 10px;text-align:center">Drive Link</th>
          </tr>
        </thead>
        <tbody>{top10_rows}</tbody>
      </table>
      {rest_section}
      {failed_section}

      <hr style="margin-top:32px;border:none;border-top:1px solid #e0e0e0">
      <p style="color:#9aa0a6;font-size:11px">
        Automated report from NAS → Google Drive Sync pipeline.
      </p>
    </div>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = smtp_user
    msg["To"]      = ", ".join(recipients)
    msg.attach(MIMEText(body, "html"))

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.login(smtp_user, smtp_app_password)
            server.sendmail(smtp_user, recipients, msg.as_string())
        log.info("Run summary email sent to %s", recipients)
        return True
    except Exception as exc:
        log.error("Failed to send summary email: %s", exc)
        return False
