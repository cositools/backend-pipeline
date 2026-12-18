# Render a run record (JSON) to self-contained joblog HTML.
# Run record: {"sequence", "stream", "pipeline", "started", "finished",
#              "tasks": [{"name", "status", "started", "finished", "detail"}, ...]}

from __future__ import annotations

import html
import logging
from pathlib import Path
from typing import Any

from . import fitsbase

log = logging.getLogger(__name__)

_STATUS_COLORS = {"success": "#1a7f37", "warning": "#9a6700", "failed": "#cf222e"}

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>COSI SDOC joblog — {sequence}</title>
<style>
  body {{ font-family: -apple-system, "Segoe UI", sans-serif; margin: 2rem auto; max-width: 60rem; color: #1f2328; }}
  h1 {{ font-size: 1.3rem; }}
  table {{ border-collapse: collapse; width: 100%; font-size: 0.9rem; }}
  th, td {{ border: 1px solid #d1d9e0; padding: 0.4rem 0.6rem; text-align: left; vertical-align: top; }}
  th {{ background: #f6f8fa; }}
  .meta td:first-child {{ font-weight: 600; width: 12rem; }}
  .status {{ font-weight: 700; }}
  pre {{ margin: 0; white-space: pre-wrap; font-size: 0.8rem; }}
  footer {{ margin-top: 1.5rem; font-size: 0.8rem; color: #59636e; }}
</style>
</head>
<body>
<h1>COSI SDOC processing log — sequence {sequence}</h1>
<table class="meta">
{meta_rows}
</table>
<h2 style="font-size:1.1rem">Tasks</h2>
<table>
<tr><th>Task</th><th>Status</th><th>Started (UTC)</th><th>Finished (UTC)</th><th>Detail</th></tr>
{task_rows}
</table>
<footer>Generated {generated} UTC · COSI SDOC pipeline</footer>
</body>
</html>
"""


def _meta_row(key: str, value: str) -> str:
    return f"<tr><td>{html.escape(key)}</td><td>{html.escape(value)}</td></tr>"


def _task_row(task: dict[str, Any]) -> str:
    status = str(task.get("status", "unknown")).lower()
    color = _STATUS_COLORS.get(status, "#59636e")
    detail = str(task.get("detail", ""))
    return (
        "<tr>"
        f"<td>{html.escape(str(task.get('name', '?')))}</td>"
        f'<td class="status" style="color:{color}">{html.escape(status)}</td>'
        f"<td>{html.escape(str(task.get('started', '')))}</td>"
        f"<td>{html.escape(str(task.get('finished', '')))}</td>"
        f"<td><pre>{html.escape(detail)}</pre></td>"
        "</tr>"
    )


def write_joblog(path: Path | str, run: dict[str, Any]) -> Path:
    sequence = str(run.get("sequence", "unknown"))
    meta_rows = "\n".join(
        _meta_row(label, str(run.get(key, "")))
        for label, key in [
            ("Sequence", "sequence"),
            ("Data stream", "stream"),
            ("Pipeline", "pipeline"),
            ("Run started (UTC)", "started"),
            ("Run finished (UTC)", "finished"),
        ]
    )
    task_rows = "\n".join(_task_row(t) for t in run.get("tasks", []))
    page = _PAGE.format(
        sequence=html.escape(sequence),
        meta_rows=meta_rows,
        task_rows=task_rows,
        generated=fitsbase.now_iso(),
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page)
    log.info("joblog.written", extra={"path": str(path), "sequence": sequence})
    return path
