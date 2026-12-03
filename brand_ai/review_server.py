"""Minimal local review queue (stdlib only). Binds to 127.0.0.1. Approve / reject / edit each draft by hand.
Approval here never sends anything; sending is a separate, disabled step."""
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

from . import db, review

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Brand AI review queue</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{{font:15px system-ui;margin:16px auto;max-width:860px;padding:0 16px;background:#fafafa;color:#222}}
.card{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:14px;margin:14px 0}}
.fail{{border-color:#c33}} .meta{{color:#666;font-size:13px}} textarea{{width:100%;min-height:260px;font:13px monospace}}
input[type=text]{{width:100%}} button{{margin-right:8px}} .issues{{color:#c33}}</style></head><body>
<h1>Review queue ({n} pending)</h1><p class="meta">Nothing is sent from here. Every approval is recorded with your name.</p>
{msg}{cards}</body></html>"""

CARD = """<div class="card {cls}"><div class="meta">{email} · {persona} · {slot} · <b>{etype}</b> · QA: {qa}</div>
<div class="issues">{issues}</div><p class="meta">Angle: {angle}</p>
<form method="post"><input type="hidden" name="id" value="{id}">
Subject <input type="text" name="subject" value="{subject}">
<textarea name="body">{body}</textarea>
Your name <input type="text" name="reviewer" required> Note <input type="text" name="note">
<p><button name="decision" value="approved">Approve</button><button name="decision" value="rejected">Reject</button></p>
</form></div>"""


def serve(role, port=8765):
    conn = db.connect(role)

    class H(BaseHTTPRequestHandler):
        def _page(self, msg=""):
            rows = review.pending(conn)
            cards = "".join(CARD.format(
                cls="fail" if d["qa_status"] == "failed" else "", email=html.escape(d["email"]),
                persona=html.escape(d["persona"] or ""), slot=d["slot_date"], etype=d["email_type"],
                qa=d["qa_status"], issues=html.escape("; ".join(d["qa_result"].get("issues", []))),
                angle=html.escape(d["angle"] or ""), id=d["id"], subject=html.escape(d["subject"]),
                body=html.escape(d["body_text"])) for d in rows)
            out = PAGE.format(n=len(rows), msg=msg, cards=cards).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):
            self._page()

        def do_POST(self):
            f = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
            orig = db.fetchone(conn, "select subject, body_text from app.drafts where id=%s", (f.get("id"),))
            try:
                subject = f.get("subject") if orig and f.get("subject") != orig["subject"] else None
                body = f.get("body", "").replace("\r\n", "\n")
                body = body if orig and body != orig["body_text"] else None
                r = review.decide(conn, f["id"], f["decision"], f.get("reviewer", ""), f.get("note") or None,
                                  subject, body)
                msg = f"<p><b>{html.escape(r)}</b></p>"
            except Exception as e:   # show the reason (e.g. missing disclaimer) instead of crashing
                msg = f"<p class='issues'><b>Not saved:</b> {html.escape(str(e))}</p>"
            self._page(msg)

    print(f"Review queue on http://127.0.0.1:{port}")
    HTTPServer(("127.0.0.1", port), H).serve_forever()
