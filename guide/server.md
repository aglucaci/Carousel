# Web app and API

The web app and the REST API run on one server, with a database and a worker that does the scans.

## The quick way: Docker

From a checkout, this starts everything. Then open <http://localhost:3000>.

```bash ci="docker compose"
docker compose up
```

Put settings such as `OPENALEX_API_KEY` in a `.env` file next to `docker-compose.yml`; the top of that file lists them. Everything is
reachable only from your own computer until you change that.

## Run the pieces yourself

You need Postgres with the pgvector extension, and Redis. Install the `[server]` extra, then point CAROUSEL at both:

```bash ci="pip install -e"
pip install -e ".[server]"
```

```bash
export CAROUSEL_DATABASE_URL=postgresql://user:pass@localhost/carousel
export CAROUSEL_REDIS_URL=redis://localhost:6379/0
carousel db upgrade
```

Run `carousel db upgrade` again after every update. Start the API in one terminal:

```bash background
carousel api serve
```

and the scan worker in another. Run exactly one:

```bash background
carousel worker
```

The web app needs Node 20.9 or later:

```bash ci="npm run build"
cd apps/web && npm ci && npm run build && npm run start
```

## Use the API

Create a radar from a config:

```bash
curl -fsS -X POST http://127.0.0.1:8000/api/v1/radars \
  -H "Content-Type: application/json" \
  -d '{"config": {"radar_id": "phage-therapy", "radar_name": "Phage therapy", "sources": ["pubmed"], "queries": ["phage therapy"]}}'
```

Start a scan. It runs in the background, and the answer has a `status_url` to check:

```bash starts-job
curl -fsS -X POST http://127.0.0.1:8000/api/v1/radars/phage-therapy/runs
```

```bash
curl -fsS http://127.0.0.1:8000/api/v1/jobs/JOB_ID
```

Once it has finished, read the ranked papers, and the reasons for one of them:

```bash
curl -fsS http://127.0.0.1:8000/api/v1/radars/phage-therapy/papers
curl -fsS "http://127.0.0.1:8000/api/v1/papers/PAPER_ID/explanation?radar_id=phage-therapy"
```

Give feedback:

```bash
curl -fsS -X POST http://127.0.0.1:8000/api/v1/feedback \
  -H "Content-Type: application/json" \
  -d '{"radar_id": "phage-therapy", "paper_id": "PAPER_ID", "action": "save"}'
```

The [REST API reference](api.md) has every route.

## Digests and schedules

Set a radar to scan daily or weekly, from its page in the app or here:

```bash
curl -fsS -X PATCH http://127.0.0.1:8000/api/v1/radars/phage-therapy \
  -H "Content-Type: application/json" -d '{"schedule": "daily"}'
```

The scheduler queues scans when they are due, and the weekly topic counts. Keep `carousel scheduler` running, or call this
from cron:

```bash
carousel scheduler --once
```

Every radar has an RSS feed at `/api/v1/radars/RADAR_ID/feed.xml`. To send digests by email, set `CAROUSEL_SMTP_HOST` and
`CAROUSEL_SMTP_FROM`, then add recipients on the radar's page.

## Who can get in

Until you add users, the server has no sign-in: **anyone who can reach it can use it**. Setting `CAROUSEL_API_TOKEN` makes direct
API writes need that token, but the web app adds it for everyone who opens the app. Keep such a server private.

To share a server, add people. Each gets a token, shown once; send it to them privately:

```bash
carousel users add ana --name "Ana"
carousel users grant phage-therapy ana --role owner
```

**The first user switches the server over for good.** From then on:

- every request needs a user's token, and `CAROUSEL_API_TOKEN` stops working;
- a radar is visible only to its members. The ones you already had belong to a user called `local`, which is why you grant
  yourself yours, as above.

People sign in to the web app with their token. In the API, send it with each request:

```bash
TOKEN=$(carousel users token ana | tail -1)
curl -fsS -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/v1/radars
```

| Role | Can |
| --- | --- |
| Viewer | Read the radar |
| Editor | Also scan it, change it, and give feedback |
| Owner | Also share it and remove people |

Two things are shared by everyone: a radar has one list, so a paper one member saves or dismisses isn't recommended to the others
again; and any signed-in user can search the papers the server has collected, though not see which radar found them. Use HTTPS
if the server isn't only on your own computer.

`carousel users revoke ana` ends all of Ana's tokens.
