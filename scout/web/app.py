"""Scout dashboard: localhost FastAPI + Jinja2, plain forms, no JS required."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import re

import markdown as md
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from scout import db
from scout.judge import discover

TEMPLATES = Path(__file__).parent / "templates"
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "127.0.0.1:8777", "localhost:8777",
                 "testserver"}
CSP = ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")

# Dossiers are LLM output derived from fetched third-party pages, so their
# markdown is rendered through an allowlist: no tags, attributes, or URLs that
# could execute. Anything not allowed is escaped and shown as text.
_ALLOWED_TAGS = {"p", "br", "ul", "ol", "li", "strong", "em", "code", "pre",
                 "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "table",
                 "thead", "tbody", "tr", "th", "td"}
_TAG_RE = re.compile(r"<\s*/?\s*([a-zA-Z][a-zA-Z0-9]*)([^>]*)>")


def sanitize_html(html: str) -> str:
    def keep(m):
        tag = m.group(1).lower()
        attrs = m.group(2)
        if tag not in _ALLOWED_TAGS:
            return ""  # drop the tag entirely, its text content survives
        if attrs.strip():
            closing = "/" if m.group(0).lstrip("<").lstrip().startswith("/") else ""
            return f"<{closing}{tag}>"
        return m.group(0)
    return _TAG_RE.sub(keep, html or "")


def render_md(text: str) -> str:
    return sanitize_html(md.markdown(text or ""))


_env = Environment(loader=FileSystemLoader(TEMPLATES),
                   autoescape=select_autoescape(["html", "htm", "xml", "j2"],
                                                default=True,
                                                default_for_string=True))
_env.filters["md"] = render_md
_env.filters["payload"] = lambda text: json.loads(text) if text else {}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def create_app(db_path=None) -> FastAPI:
    app = FastAPI(title="scout")
    app.state.db_path = db_path
    app.state.started = now_iso()

    @app.get("/healthz")
    def healthz():
        """The poll compares this to source mtimes and restarts a stale
        server: the review-queue fix once sat invisible for 16 days behind
        a KeepAlive process still serving launch-day code."""
        return JSONResponse({"started": app.state.started})

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """Host allowlist stops DNS rebinding; origin check stops cross-site
        POSTs. The dashboard is unauthenticated by design, so these are the
        only things standing between it and any page the user has open."""
        host = (request.headers.get("host") or "").lower()
        if host and host.split(",")[0].strip() not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "bad host"}, status_code=421)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin:
                netloc = origin.split("//", 1)[-1].lower()
                if netloc not in ALLOWED_HOSTS:
                    return JSONResponse({"detail": "cross-origin write refused"},
                                        status_code=403)
            else:
                referer = request.headers.get("referer", "")
                if referer:
                    netloc = referer.split("//", 1)[-1].split("/", 1)[0].lower()
                    if netloc not in ALLOWED_HOSTS:
                        return JSONResponse({"detail": "cross-origin write refused"},
                                            status_code=403)
                sfs = request.headers.get("sec-fetch-site")
                if sfs and sfs not in ("same-origin", "none"):
                    return JSONResponse({"detail": "cross-origin write refused"},
                                        status_code=403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def conn_for():
        return db.connect(app.state.db_path)

    def page(name, **ctx):
        return HTMLResponse(_env.get_template(f"{name}.html.j2").render(**ctx))

    @app.get("/", response_class=HTMLResponse)
    def index():
        return RedirectResponse("/review", status_code=303)

    @app.get("/review", response_class=HTMLResponse)
    def review(page_num: int = 1):
        conn = conn_for()
        now = now_iso()
        per_page = 100
        # Filter actioned rows in SQL: doing it in Python after LIMIT meant the
        # limit counted already-handled postings and the queue read as empty
        # while hundreds of unreviewed ones sat below the cut.
        base = """
            FROM scores s JOIN postings p ON p.id=s.posting_id
            LEFT JOIN companies c ON c.id=p.company_id
            WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)
              AND p.closed_at IS NULL
              AND s.verdict IN ('apply_now','judgment')
              -- 'unscored' is a pipeline state, not an action item: 232 of
              -- them once buried the actionable queue. Coverage lives on the
              -- System page and in the coverage invariant, not here.
              AND NOT EXISTS (SELECT 1 FROM events e WHERE e.posting_id=p.id
                              AND e.kind IN ('action_dismissed','action_applied'))
              AND NOT EXISTS (SELECT 1 FROM events e WHERE e.posting_id=p.id
                              AND e.kind='action_snoozed'
                              AND json_extract(e.payload_json,'$.until') > ?)
        """
        total = conn.execute("SELECT COUNT(*) c " + base, (now,)).fetchone()["c"]
        rows = conn.execute(
            "SELECT s.*, p.id AS pid, p.title, p.url, p.location, p.first_seen, "
            "p.jd_text, c.name AS company, c.tier, c.id AS cid " + base +
            # unscored first: those are failures needing a human, and a NULL
            # score would otherwise sort them to the very bottom
            " ORDER BY CASE WHEN s.verdict='unscored' THEN 0 ELSE 1 END, "
            " COALESCE(s.score,0) DESC, p.first_seen DESC LIMIT ? OFFSET ?",
            (now, per_page, (max(page_num, 1) - 1) * per_page)).fetchall()
        conn.close()
        return page("review", rows=rows, active="review", total=total,
                    page_num=max(page_num, 1), per_page=per_page)

    @app.post("/postings/{pid}/action")
    def posting_action(pid: int, action: str = Form(...),
                       reason: str = Form(""), variant: str = Form("")):
        conn = conn_for()
        row = conn.execute("SELECT * FROM postings WHERE id=?", (pid,)).fetchone()
        if action == "applied":
            with conn:
                conn.execute(
                    "INSERT INTO applications (company_id, posting_id, status, "
                    "variant_sent, applied_at) VALUES (?, ?, 'applied', ?, ?)",
                    (row["company_id"], pid, variant or None, now_iso()))
            db.record_event(conn, "action_applied", posting_id=pid,
                            company_id=row["company_id"], variant=variant)
        elif action == "star":
            db.record_event(conn, "action_starred", posting_id=pid,
                            company_id=row["company_id"])
        elif action == "snooze":
            until = (datetime.now(timezone.utc) + timedelta(days=7)
                     ).strftime("%Y-%m-%dT%H:%M:%SZ")
            db.record_event(conn, "action_snoozed", posting_id=pid,
                            company_id=row["company_id"], until=until)
        elif action == "dismiss":
            db.record_event(conn, "action_dismissed", posting_id=pid,
                            company_id=row["company_id"], reason=reason)
        conn.close()
        return RedirectResponse("/review", status_code=303)

    @app.get("/companies", response_class=HTMLResponse)
    def companies(tier: str = "", category: str = "", channel: str = "", q: str = ""):
        conn = conn_for()
        sql = ("SELECT c.*, (SELECT COUNT(*) FROM postings p WHERE p.company_id=c.id "
               "AND p.closed_at IS NULL) AS open_postings FROM companies c WHERE 1=1")
        args = []
        for field, val in (("tier", tier), ("category", category), ("channel", channel)):
            if val:
                sql += f" AND c.{field}=?"
                args.append(val)
        if q:
            sql += " AND c.name LIKE ?"
            args.append(f"%{q}%")
        sql += (" ORDER BY CASE c.tier WHEN '1' THEN 0 WHEN '2' THEN 1 WHEN '3' THEN 2 "
                "WHEN 'watch' THEN 3 ELSE 4 END, c.name LIMIT 400")
        rows = conn.execute(sql, args).fetchall()
        cats = [r["category"] for r in conn.execute(
            "SELECT DISTINCT category FROM companies WHERE category IS NOT NULL "
            "ORDER BY category")]
        conn.close()
        return page("companies", rows=rows, cats=cats, active="companies",
                    tier=tier, category=category, channel=channel, q=q)

    @app.get("/companies/{cid}", response_class=HTMLResponse)
    def company(cid: int):
        conn = conn_for()
        comp = conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()
        dossiers = conn.execute(
            "SELECT * FROM dossiers WHERE company_id=? ORDER BY generated_at DESC "
            "LIMIT 6", (cid,)).fetchall()
        postings = conn.execute("""
            SELECT p.*, (SELECT verdict FROM scores s WHERE s.posting_id=p.id
                         ORDER BY s.id DESC LIMIT 1) AS verdict,
                        (SELECT score FROM scores s WHERE s.posting_id=p.id
                         ORDER BY s.id DESC LIMIT 1) AS score
            FROM postings p WHERE p.company_id=? ORDER BY p.closed_at IS NOT NULL,
            p.first_seen DESC LIMIT 50""", (cid,)).fetchall()
        contacts = conn.execute(
            "SELECT * FROM contacts WHERE company_id=? ORDER BY next_touch_due",
            (cid,)).fetchall()
        events = conn.execute(
            "SELECT * FROM events WHERE company_id=? ORDER BY id DESC LIMIT 25",
            (cid,)).fetchall()
        boards = conn.execute(
            "SELECT * FROM boards WHERE company_id=?", (cid,)).fetchall()
        conn.close()
        return page("company", c=comp, dossiers=dossiers, postings=postings,
                    contacts=contacts, events=events, boards=boards,
                    active="companies")

    @app.post("/companies/{cid}/update")
    def company_update(cid: int, tier: str = Form(""), note: str = Form(""),
                       request_kind: str = Form("")):
        conn = conn_for()
        if tier:
            with conn:
                conn.execute("UPDATE companies SET tier=?, updated_at=datetime('now') "
                             "WHERE id=?", (tier, cid))
            db.record_event(conn, "tier_changed", company_id=cid, tier=tier)
        if note:
            db.record_event(conn, "note_added", company_id=cid, note=note)
        if request_kind in ("research", "brief"):
            db.record_event(conn, f"{request_kind}_requested", company_id=cid)
        conn.close()
        return RedirectResponse(f"/companies/{cid}", status_code=303)

    @app.get("/pipeline", response_class=HTMLResponse)
    def pipeline():
        conn = conn_for()
        rows = conn.execute("""
            SELECT a.*, c.name AS company, p.title FROM applications a
            LEFT JOIN companies c ON c.id=a.company_id
            LEFT JOIN postings p ON p.id=a.posting_id
            ORDER BY a.deadline IS NULL, a.deadline, a.updated_at DESC""").fetchall()
        statuses = ["watching", "preparing", "applied", "in_process", "interview",
                    "offer", "rejected", "passed"]
        grouped = {s: [r for r in rows if r["status"] == s] for s in statuses}
        conn.close()
        return page("pipeline", grouped=grouped, statuses=statuses, active="pipeline")

    @app.post("/applications/{aid}/status")
    def application_status(aid: int, status: str = Form(...),
                           next_action: str = Form("")):
        conn = conn_for()
        with conn:
            conn.execute(
                "UPDATE applications SET status=?, next_action=COALESCE(NULLIF(?, ''), "
                "next_action), updated_at=datetime('now') WHERE id=?",
                (status, next_action, aid))
        db.record_event(conn, "application_status", application_id=aid, status=status)
        conn.close()
        return RedirectResponse("/pipeline", status_code=303)

    @app.get("/contacts", response_class=HTMLResponse)
    def contacts():
        conn = conn_for()
        rows = conn.execute("""
            SELECT ct.*, c.name AS company FROM contacts ct
            LEFT JOIN companies c ON c.id=ct.company_id
            ORDER BY ct.next_touch_due IS NULL, ct.next_touch_due""").fetchall()
        comps = conn.execute(
            "SELECT id, name FROM companies WHERE curated=1 ORDER BY name").fetchall()
        conn.close()
        return page("contacts", rows=rows, comps=comps, now=now_iso(),
                    active="contacts")

    @app.post("/contacts")
    def add_contact(company_id: int = Form(...), name: str = Form(...),
                    title: str = Form(""), state: str = Form("identified"),
                    cadence_days: int = Form(14), notes: str = Form("")):
        conn = conn_for()
        due = (datetime.now(timezone.utc) + timedelta(days=cadence_days)
               ).strftime("%Y-%m-%dT%H:%M:%SZ")
        with conn:
            conn.execute(
                "INSERT INTO contacts (company_id, name, title, state, cadence_days, "
                "next_touch_due, notes, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, 'user')",
                (company_id, name, title, state, cadence_days, due, notes))
        conn.close()
        return RedirectResponse("/contacts", status_code=303)

    @app.post("/contacts/{ctid}/touch")
    def touch_contact(ctid: int, state: str = Form("")):
        conn = conn_for()
        row = conn.execute("SELECT * FROM contacts WHERE id=?", (ctid,)).fetchone()
        cadence = row["cadence_days"] or 14
        due = (datetime.now(timezone.utc) + timedelta(days=cadence)
               ).strftime("%Y-%m-%dT%H:%M:%SZ")
        with conn:
            conn.execute(
                "UPDATE contacts SET last_touch_at=?, next_touch_due=?, "
                "state=COALESCE(NULLIF(?, ''), state), updated_at=datetime('now') "
                "WHERE id=?", (now_iso(), due, state, ctid))
        db.record_event(conn, "contact_touched", contact_id=ctid,
                        company_id=row["company_id"])
        conn.close()
        return RedirectResponse("/contacts", status_code=303)

    @app.get("/calendar", response_class=HTMLResponse)
    def calendar():
        conn = conn_for()
        apps = conn.execute("""
            SELECT a.*, c.name AS company FROM applications a
            LEFT JOIN companies c ON c.id=a.company_id
            WHERE a.deadline IS NOT NULL AND a.status NOT IN
                  ('rejected','passed','offer')
            ORDER BY a.deadline""").fetchall()
        score_deadlines = conn.execute("""
            SELECT s.deadline_date, p.title, p.url, c.name AS company
            FROM scores s JOIN postings p ON p.id=s.posting_id
            LEFT JOIN companies c ON c.id=p.company_id
            WHERE s.deadline_date IS NOT NULL AND p.closed_at IS NULL
            ORDER BY s.deadline_date""").fetchall()
        conn.close()
        return page("calendar", apps=apps, score_deadlines=score_deadlines,
                    today=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                    active="calendar")

    @app.get("/system", response_class=HTMLResponse)
    def system():
        conn = conn_for()
        boards = conn.execute("""
            SELECT b.*, c.name AS company FROM boards b
            LEFT JOIN companies c ON c.id=b.company_id
            ORDER BY b.consecutive_failures DESC, b.last_ok_at""").fetchall()
        proposals = conn.execute(
            "SELECT * FROM dossiers WHERE kind='discovery_proposal' AND status='fresh'"
        ).fetchall()
        judge_calls = conn.execute(
            "SELECT * FROM events WHERE kind='judge_call' ORDER BY id DESC LIMIT 20"
        ).fetchall()
        events = conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT 40").fetchall()
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT * FROM meta")}
        from scout.ingest import filters
        excluded = filters.counts(conn)
        excluded_sample = conn.execute("""
            SELECT p.title, p.location, p.url, p.excluded_reason, c.name AS company
            FROM postings p JOIN companies c ON c.id=p.company_id
            WHERE p.excluded_reason IS NOT NULL AND p.closed_at IS NULL
              AND c.curated=1 AND c.tier IN ('1','2')
            ORDER BY RANDOM() LIMIT 12""").fetchall()
        conn.close()
        return page("system", boards=boards, proposals=proposals,
                    judge_calls=judge_calls, events=events, meta=meta,
                    excluded=excluded,
                    excluded_sample=excluded_sample, active="system")

    @app.post("/dossiers/{did}/discovery")
    def discovery_decision(did: int, decision: str = Form(...)):
        conn = conn_for()
        if decision == "approve":
            discover.approve_proposal(conn, did)
        else:
            with conn:
                conn.execute("UPDATE dossiers SET status='declined' WHERE id=?",
                             (did,))
        conn.close()
        return RedirectResponse("/system", status_code=303)

    return app
