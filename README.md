# Contact Us submission service

A Python FastAPI Worker on Cloudflare that accepts submissions from the Contact Us dialog on
https://andexor.net/ and stores each one as a row in the D1 table `contact_us`. Served at
`andexor.net/api/contact*`. See `PRD.md` for the requirements.

## Endpoints

- `POST /api/contact`: accepts a JSON body (`Content-Type: application/json`) or a form body
  (anything else). Stores the keys `name`, `email`, `phone`, `website`, `help`, `sourcePath`
  plus request metadata. Returns `{"ok": true, "id": <row id>}`. Returns HTTP 500
  `{"ok": false}` if the insert fails.
- `OPTIONS /api/contact`: CORS preflight, HTTP 204.
- `GET /api/contact/health`: returns `{"ok": true}`.

CORS: the `Access-Control-Allow-Origin` header echoes the request's `Origin` when it is listed
in the `ALLOWED_ORIGINS` var in `wrangler.jsonc` (comma-separated). It currently allows
`https://andexor.net`, `http://localhost:3000`, and `http://localhost:8787` for local testing.
Previews also allow the website's preview, `https://preview-andexor-net-website.andexor.workers.dev`.

## Leads in Andexor Carmen

After a submission's row is stored, the Worker calls `create_lead` on Andexor Carmen over a
Service Binding named `CARMEN`, with the source `CONTACT_US` and the row id as the source
reference. Production binds `andexor-carmen-api`. The `previews` block binds
`andexor-carmen-api-preview`, which is a Worker of its own, so a preview never writes to
production Carmen and production never writes to the preview.

- The form's `sourcePath` is sent as a fact with the key `contact_us_path`.
- Every submission is sent, with whatever fields the form gave. Carmen decides which leads it
  takes. Today it refuses a lead with no website, no name, and no email, and a lead whose contact
  has only a phone.
- The form never fails because of Carmen. The answer stays `{"ok": true, "id": ...}` once the row
  is stored.
- The outcome is in the Worker log as `carmen lead ok`, `refused`, or `failed`, with
  the row id and without the person's details.
- Each outcome is recorded in the D1 table `carmen_handoff`, one row per `contact_us` row:
  `sent`, `refused`, `failed`, or `gave_up`, with the number of attempts and the last error code
  (Carmen's error for a refusal, the exception type for a failure).
- A refusal is final: it is Carmen's decision about the lead, and sending it again gets the same
  answer. A failure (the call itself broke) is retried by a cron trigger every 5 minutes, with
  backoff from 5 minutes doubling up to 6 hours, for at most 10 attempts, then marked `gave_up`.
- The cron also sends rows from the last hour that have no `carmen_handoff` row at all, which
  covers a request that died, or a status write that failed, after the row was stored. Carmen
  matches leads on the source reference, so sending a row again does not duplicate it.
- `carmen_handoff` is created by a D1 migration (see Schema). Preview versions do not run crons.

## Schema

The tables are defined by the D1 migrations in `migrations/`, applied by `./migrate.sh`, which
runs `wrangler d1 migrations apply` and records each migration in the database's `d1_migrations`
table. The Worker runs no DDL. CI applies the migrations to the preview database before every
preview deploy (so before merge), and to production before the production deploy (after merge).
To change the schema, add the next numbered file to `migrations/`; never edit an applied one.

`0001_create_contact_us.sql` uses `IF NOT EXISTS` because both databases had `contact_us` before
migrations existed; there it is only recorded as applied.

## Prerequisites

- `uv` for Python packages (`install-uv.sh`).
- `cf` CLI, logged in to the Cloudflare account (`install-cf.sh`, then `cf` login).
- Node.js on PATH (`pywrangler` needs it).

Do not use pip, npm, or npx for Python packages in this project.

## Setup

```sh
uv sync
uv run scripts/create_db.py
./migrate.sh production
```

`create_db.py` creates the D1 database `andexor-net-website-contact-us` if it does not exist,
and writes the database id into the `DB` binding in `wrangler.jsonc`. `migrate.sh` creates the
tables. Both are safe to run again.

## Run locally

```sh
uv run pywrangler dev
```

Then, in another terminal:

```sh
curl -X POST http://localhost:8787/api/contact -H 'Content-Type: application/json' \
  -d '{"name":"Test JSON","email":"test-json@example.com"}'
curl http://localhost:8787/api/contact/health
```

`scripts/query_db.py` always reads the remote (production) database through the cf CLI.

## Deploy

```sh
uv run pywrangler deploy
```

Dependencies are bundled from `pyproject.toml`. The Worker is reachable only through the
`andexor.net/api/contact*` route (`workers_dev` is false).

## Test

There are no unit or functional tests. Smoke test the deployed service:

```sh
curl -i -X POST https://andexor.net/api/contact -H 'Content-Type: application/json' \
  -d '{"name":"Test JSON","email":"test-json@example.com","phone":"","website":"","help":"test","sourcePath":"/"}'
curl -i -X POST https://andexor.net/api/contact \
  -d 'name=Test+Form&email=test-form%40example.com&phone=&website=&help=test&sourcePath=%2F'
curl -i https://andexor.net/api/contact/health
```

Then print the stored rows:

```sh
uv run scripts/query_db.py
```

## Files

- `pyproject.toml`: uv project, FastAPI and python-multipart dependencies, workers-py dev tools.
- `uv.lock`: locked dependency versions. Keep it in the repo.
- `wrangler.jsonc`: Worker name, entry point, route, `ALLOWED_ORIGINS` var, D1 binding, `CARMEN` Service Binding.
- `migrations/`: D1 migrations, the only place tables are defined.
- `migrate.sh`: apply the migrations to `production` or `preview`.
- `src/worker.py`: FastAPI app and the Worker entrypoint.
- `pyrightconfig.json`: strict type checking, for Pylance and for `type-check.sh`.
- `type-check.sh`: strict type check with Pyright, as Pylance uses. The pipeline runs it before
  the preview is deployed. All code must pass it: annotate every parameter and return value, and
  type JavaScript objects from the Workers runtime `Any`.
- `specs/`: one spec for each change of a requirement or a behavior.
- `scripts/create_db.py`: create the database, record `database_id`.
- `scripts/query_db.py`: print all rows as one JSON array.

## Preview environment (pull requests)

Each pull request branch gets its own Cloudflare Worker Preview. All previews share one
persistent D1 database named `andexor-net-website-contact-us-preview`, so test submissions never
touch production data. Set it up and remove it with scripts, not by hand:

```sh
./preview-create.sh                        # create the preview database, write the previews block, apply the migrations
./preview-create.sh --enable-preview-urls  # one time only: give previews a workers.dev address
./preview-delete.sh                        # decommission: delete previews, the preview database, and the config block
./preview-delete.sh --preview NAME         # delete one preview only (use this for previews deployed by hand)
```

Both scripts are safe to run again, read their names from `wrangler.jsonc`, and never touch the
production Worker, route, or database. Commit `wrangler.jsonc` after running the create script.

CI builds previews with `uv run pywrangler preview`. To deploy one by hand:

```sh
uv run pywrangler preview --name my-test
```

CI always deploys to one preview named `preview`, so previews do not pile up and runs take turns. It is served at `https://preview-andexor-net-website-contact-us.andexor.workers.dev`.
Previews are public. Cloudflare adds `X-Robots-Tag: noindex` to workers.dev preview URLs, so
search engines are told not to index them. The production route `andexor.net/api/contact*` is
not affected.
