"""Build a standalone local comparison from aggregate replay reports."""

import html
import json


def comparison(home):
    rows = []
    for path in sorted(home.glob("replay-*.json")):
        r = json.loads(path.read_text(encoding="utf8"))
        config = f"{r['max_side']}px / det {r['detector_threshold']} / cos {r['threshold']} / margin {r['margin']} / {r['confirmations']} frame / {r['enrollment_limit']} mẫu / {r['preprocess']} / {r['alignment']}"

        def percent(value):
            return "—" if value is None else f"{value:.1%}"

        cells = [
            path.stem,
            r["split"],
            config,
            str(r["counts"]["visits"]),
            percent(r["FAR"]),
            percent(r["FRR"]),
            percent(r["correct_grant_rate"]),
            str(r["counts"]["wrong_grant"]),
            f"{r['latency']['observe_ms']['p95']:.1f}",
        ]
        bar = r["correct_grant_rate"]
        chart = "" if bar is None else f'<meter min="0" max="1" value="{bar}"></meter>'
        rows.append(
            "<tr>"
            + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells)
            + "<td>"
            + chart
            + "</td></tr>"
        )
    headings = [
        "Báo cáo",
        "Tập",
        "Cấu hình",
        "Lượt",
        "FAR",
        "FRR",
        "Mở đúng",
        "Mở sai (lượt)",
        "AI p95 (ms)",
        "Tỷ lệ mở đúng",
    ]
    (home / "replay-comparison.html").write_text(
        '<!doctype html><html lang="vi"><meta charset="utf-8"><title>So sánh replay</title>'
        "<style>body{font:16px system-ui;margin:2rem}table{border-collapse:collapse}td,th{padding:.6rem;border:1px solid #aaa}</style>"
        "<h1>So sánh replay ngoại tuyến</h1><table><thead><tr>"
        + "".join(f"<th>{h}</th>" for h in headings)
        + "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></html>",
        encoding="utf8",
    )
