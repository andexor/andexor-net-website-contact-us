# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Andexor Network, Inc.
# Author: Ed Jenkins <ed@andexor.net>

import asyncio
import importlib
from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime, timedelta, timezone
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pyodide.ffi import to_js
from workers import WorkerEntrypoint

FORM_KEYS = ("name", "email", "phone", "website", "help", "sourcePath")
DEFAULT_ORIGINS = "https://andexor.net"

app = FastAPI()


def _runtime_module(name: str) -> Any:
    """A module of the Workers runtime ("js", "asgi"). It exists only inside a Worker, so it has no types."""
    return importlib.import_module(name)


def _env(request: Request) -> Any:
    return request.scope["env"]


def _text(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, (bool, int, float)):
        return str(value)
    return None


def _allowed_origins(request: Request) -> list[str]:
    """Comma-separated ALLOWED_ORIGINS var, as a list with the first entry as default."""
    raw: str = getattr(_env(request), "ALLOWED_ORIGINS", None) or DEFAULT_ORIGINS
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def _lead(row_id: int, fields: dict[str, str | None]) -> dict[str, Any]:
    """The lead Carmen gets for a stored row: whatever the form gave, with the empty fields left out.
    Which leads are taken is Carmen's decision, not ours."""
    clean = {key: (fields[key] or "").strip() for key in ("name", "email", "phone", "website", "help", "sourcePath")}
    lead: dict[str, Any] = {
        "source": "CONTACT_US",
        "source_ref": str(row_id),
        "website": clean["website"],
        "note": clean["help"],
        "contact": {key: clean[key] for key in ("name", "email", "phone") if clean[key]},
        # The page the form was sent from. Not source_ref: Carmen matches on that, and would merge strangers.
        "facts": [{"key": "contact_us_path", "value": clean["sourcePath"]}] if clean["sourcePath"] else [],
    }
    # No top-level "name": that is the company's name, and the form's name is the person's.
    return {key: value for key, value in lead.items() if value}


# Hand-offs to Carmen: one row in carmen_handoff (migrations/) per contact_us row once Carmen has
# been tried. sent and refused are final. A refusal is Carmen's decision about the lead (no name,
# no email, no website), and the same lead sent again gets the same answer. failed means the call
# itself broke, so the cron retries it with backoff until MAX_ATTEMPTS, then marks it gave_up.
MAX_ATTEMPTS = 10
FIRST_RETRY = timedelta(minutes=5)
LONGEST_RETRY = timedelta(hours=6)
# A contact_us row with no hand-off row is one whose request died, or whose status write failed,
# after the insert. The cron sends those too, but only recent ones, once the request is surely over.
ORPHAN_WINDOW = timedelta(hours=1)
ORPHAN_GRACE = timedelta(minutes=2)
RETRY_BATCH = 20


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _field(obj: Any, key: str) -> Any:
    """A key of a D1 result or row, whether it arrives as a dict or as a JavaScript object."""
    if isinstance(obj, dict):
        return cast(dict[str, Any], obj).get(key)
    return getattr(obj, key, None)


def _rows(result: Any) -> list[Any]:
    rows: Any = _field(result, "results")
    if hasattr(rows, "to_py"):
        rows = rows.to_py()
    return list(cast(list[Any], rows or []))


async def _send_lead(env: Any, row_id: int, fields: dict[str, str | None]) -> tuple[str, str | None]:
    """Tell Carmen about the row. Returns ("sent" | "refused" | "failed", error code or type).
    Never raises: the form must not fail because of Carmen."""
    try:
        lead = _lead(row_id, fields)
        # The argument must arrive as a plain JavaScript object, not a Map.
        from_entries: Any = _runtime_module("js").Object.fromEntries
        result: Any = await env.CARMEN.create_lead(to_js(lead, dict_converter=from_entries))
        if result.ok:
            print(f"carmen lead ok for row {row_id}: company_id={result.company_id} created={result.created}")
            return "sent", None
        print(f"carmen lead refused for row {row_id}: {result.error}: {result.message}")
        return "refused", _text(result.error)
    except Exception as exc:
        # The type only: the text of an error could repeat the person's details.
        print(f"carmen lead failed for row {row_id}: {type(exc).__name__}")
        return "failed", type(exc).__name__


async def _hand_off(env: Any, row_id: int, fields: dict[str, str | None], attempts_before: int) -> str:
    """Send the row to Carmen and record the outcome in carmen_handoff. Returns the outcome as text.
    Never raises."""
    outcome, error = await _send_lead(env, row_id, fields)
    attempts = attempts_before + 1
    now = _now()
    status = outcome
    next_attempt_at: str | None = None
    if outcome == "failed":
        if attempts >= MAX_ATTEMPTS:
            status = "gave_up"
            print(f"carmen lead gave up for row {row_id} after {attempts} attempts")
        else:
            next_attempt_at = (now + min(FIRST_RETRY * 2 ** (attempts - 1), LONGEST_RETRY)).isoformat()
    try:
        await (
            env.DB.prepare(
                "INSERT INTO carmen_handoff (contact_id, status, attempts, next_attempt_at, last_error, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(contact_id) DO UPDATE SET status = excluded.status,"
                " attempts = excluded.attempts, next_attempt_at = excluded.next_attempt_at,"
                " last_error = excluded.last_error, updated_at = excluded.updated_at"
            )
            .bind(row_id, status, attempts, next_attempt_at, error, now.isoformat())
            .run()
        )
    except Exception as exc:
        # The row is left without a status. If it is recent, the cron sends it again.
        print(f"carmen handoff write failed for row {row_id}: {type(exc).__name__}: {exc}")
    if next_attempt_at:
        status = f"{status}, retry at {next_attempt_at}"
    return status if error is None else f"{status} ({error})"


async def retry_handoffs(env: Any) -> None:
    """Cron: send again the leads whose hand-off failed, and recent rows that have no hand-off row."""
    now = _now()
    result: Any = await (
        env.DB.prepare(
            "SELECT c.id, c.name, c.email, c.phone, c.website, c.help, c.source_path,"
            " COALESCE(h.attempts, 0) AS attempts FROM contact_us c"
            " LEFT JOIN carmen_handoff h ON h.contact_id = c.id"
            " WHERE (h.status = 'failed' AND h.next_attempt_at <= ?)"
            " OR (h.contact_id IS NULL AND c.received_at >= ? AND c.received_at <= ?)"
            " ORDER BY c.id LIMIT ?"
        )
        .bind(now.isoformat(), (now - ORPHAN_WINDOW).isoformat(), (now - ORPHAN_GRACE).isoformat(), RETRY_BATCH)
        .all()
    )
    rows = _rows(result)
    if rows:
        print(f"carmen retry: {len(rows)} lead(s) to send")
    for row in rows:
        fields = {key: _text(_field(row, key)) for key in ("name", "email", "phone", "website", "help")}
        fields["sourcePath"] = _text(_field(row, "source_path"))
        await _hand_off(env, int(_field(row, "id")), fields, int(_field(row, "attempts") or 0))


# An email to the owner about each submission, sent after the response so the form does not wait.
# Configured as in andexor-carmen-api: EMAIL_TO and EMAIL_FROM are vars in wrangler.jsonc, each
# "Name <address>" or a bare address. With either one empty, no email is sent. The preview's From
# name ends in PREV, and its EMAIL_SUBJECT_PREFIX (PREV) starts every subject; production has none.
# The recipient must be a verified destination address, and the sender on a domain onboarded to
# Cloudflare Email Sending (andexor.net for this Worker). EMAIL_SKIP_HEADER, set on previews only, names a request header that
# turns the email off; CI's smoke test sends it. Production leaves it unset, so no caller can.
# wrangler.jsonc holds no comments: CI and migrate.sh read it with jq.
_background: set[asyncio.Future[None]] = set()


def _in_background(coro: Coroutine[Any, Any, None]) -> None:
    """Run coro after the response is returned. waitUntil keeps the Worker alive until it ends."""
    task = asyncio.ensure_future(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    _runtime_module("workers").wait_until(task)


def _one_line(value: str | None) -> str:
    return " ".join((value or "").split())


def _party(text: str) -> str | dict[str, str]:
    """One side of a message for the send_email binding: {email, name} for "Name <address>",
    or the bare address when no name is given."""
    text = text.strip()
    if text.endswith(">") and "<" in text:
        name, _, address = text[:-1].rpartition("<")
        name = name.strip().strip('"').strip()
        return {"email": address.strip(), "name": name} if name else address.strip()
    return text


def _subject_line(prefix: str | None, subject: str) -> str:
    """The subject as sent: after the environment's prefix and a colon, when it has one."""
    return _one_line(f"{prefix}: {subject}" if prefix else subject)


def _notification(fields: dict[str, str | None], received_at: str, database: str, carmen: str) -> dict[str, str]:
    """Subject and plain-text body of the owner's email."""
    lines = [
        f"Name: {_one_line(fields['name'])}",
        f"Email: {_one_line(fields['email'])}",
        f"Phone: {_one_line(fields['phone'])}",
        f"Website: {_one_line(fields['website'])}",
        f"Page: {_one_line(fields['sourcePath'])}",
        f"Received: {received_at}",
        "",
        "How can we help:",
        (fields["help"] or "").strip(),
        "",
        f"Database: {database}",
        f"Carmen: {carmen}",
    ]
    who = _one_line(fields["name"]) or _one_line(fields["email"]) or "no name"
    return {"subject": f"Contact form: {who}"[:150], "text": "\n".join(lines)}


async def _notify(env: Any, fields: dict[str, str | None], received_at: str, database: str, carmen: str) -> None:
    """Email the owner about a submission. Never raises: a lost email must not affect the form."""
    to = _text(getattr(env, "EMAIL_TO", None))
    sender = _text(getattr(env, "EMAIL_FROM", None))
    binding: Any = getattr(env, "EMAIL", None)
    if not to or not sender or binding is None:
        return
    try:
        content = _notification(fields, received_at, database, carmen)
        prefix = _text(getattr(env, "EMAIL_SUBJECT_PREFIX", None))
        message: dict[str, Any] = {
            "to": _party(to),
            "from": _party(sender),
            "subject": _subject_line(prefix, content["subject"]),
            "text": content["text"],
        }
        from_entries: Any = _runtime_module("js").Object.fromEntries
        await binding.send(to_js(message, dict_converter=from_entries))
        print(f"notification sent: database={database} carmen={carmen}")
    except Exception as exc:
        # The type only: the text of an error could repeat the person's details.
        print(f"notification failed: {type(exc).__name__}")


@app.middleware("http")
async def cors(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    try:
        response = await call_next(request)
    except Exception as exc:
        # Details go to the service logs only. The caller always gets a JSON 500.
        print(f"unhandled error on {request.method} {request.url.path}: {type(exc).__name__}: {exc}")
        response = JSONResponse({"ok": False}, status_code=500)
    allowed = _allowed_origins(request)
    origin = request.headers.get("origin")
    response.headers["Access-Control-Allow-Origin"] = origin if origin in allowed else allowed[0]
    response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Vary"] = "Origin"
    return response


@app.options("/api/contact")
async def contact_preflight() -> Response:
    return Response(status_code=204)


@app.get("/api/contact/health")
async def health() -> dict[str, bool]:
    return {"ok": True}


@app.post("/api/contact")
async def create_contact(request: Request) -> JSONResponse:
    content_type = request.headers.get("content-type", "")
    body: dict[str, Any]
    if content_type.startswith("application/json"):
        parsed: Any = await request.json()
        body = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
    else:
        body = dict(await request.form())

    fields = {key: _text(body.get(key)) for key in FORM_KEYS}
    headers = request.headers

    row: dict[str, str | None] = {
        "name": fields["name"],
        "email": fields["email"],
        "phone": fields["phone"],
        "website": fields["website"],
        "help": fields["help"],
        "source_path": fields["sourcePath"],
        "received_at": datetime.now(timezone.utc).isoformat(),
        "client_ip": headers.get("cf-connecting-ip"),
        "country": headers.get("cf-ipcountry"),
        "user_agent": headers.get("user-agent"),
        "referer": headers.get("referer"),
        "ray_id": headers.get("cf-ray"),
    }
    columns = ", ".join(row)
    placeholders = ", ".join("?" for _ in row)
    sql = f"INSERT INTO contact_us ({columns}) VALUES ({placeholders})"

    env = _env(request)
    received_at = row["received_at"] or ""
    skip_header = _text(getattr(env, "EMAIL_SKIP_HEADER", None))
    notify = not (skip_header and headers.get(skip_header))
    try:
        result: Any = await env.DB.prepare(sql).bind(*row.values()).run()
        row_id = int(result.meta.last_row_id)
    except Exception as exc:
        print(f"contact insert failed: {exc}")
        if notify:
            _in_background(_notify(env, fields, received_at, f"failed ({type(exc).__name__})", "not tried"))
        return JSONResponse({"ok": False}, status_code=500)

    carmen = await _hand_off(env, row_id, fields, 0)
    if notify:
        _in_background(_notify(env, fields, received_at, f"saved as row {row_id}", carmen))

    return JSONResponse({"ok": True, "id": row_id})


class Default(WorkerEntrypoint):
    async def fetch(self, request: Any) -> Any:
        env: Any = cast(Any, self).env  # the runtime's base class gives env no type
        return await _runtime_module("asgi").fetch(app, request.js_object, env)

    async def scheduled(self, controller: Any, env: Any, ctx: Any) -> None:
        # The same env the fetch handler hands to FastAPI.
        await retry_handoffs(cast(Any, self).env)
