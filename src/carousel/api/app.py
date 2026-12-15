"""CAROUSEL REST API, v1 (FastAPI). ``carousel api serve`` runs it; ``carousel worker`` runs the scans.

Configuration (environment):

``CAROUSEL_DATABASE_URL``  Postgres with pgvector, migrated with ``carousel db upgrade`` (required)
``CAROUSEL_REDIS_URL``     Redis for the scan queue (default ``redis://localhost:6379/0``)
``CAROUSEL_API_TOKEN``     One user only: if set, every write (POST) needs ``Authorization: Bearer <token>``.
                           Reads are open. Unset = open API, suitable only for local use.
                           Ignored once ``carousel users add`` has issued a user's token: then every
                           request needs one, and radars are private to their members
                           (:mod:`carousel.api.access`).
``CAROUSEL_STORE``         The engine's working store used by scans (default ``carousel.db``)
``ZOTERO_API_KEY``, ``ZOTERO_LIBRARY``, ``ZOTERO_COLLECTION``
                           Optional: where ``POST /library/zotero`` sends saved papers
``ZOTERO_USER``            With several users, the one user whose Zotero library that is

The worker (``carousel worker``) reads ``CAROUSEL_DATABASE_URL`` and ``CAROUSEL_STORE``
from its own environment; jobs carry only the scan settings.

Long operations never block a request: ``POST /radars/{id}/runs`` returns 202
with a job ID to poll at ``/jobs/{id}``.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hmac
import os
from typing import Any, Callable, Iterator, List, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from carousel import __version__
from carousel.api import access, schemas, services
from carousel.core.config import RadarConfig

API_PREFIX = "/api/v1"
OPEN_ROUTES = frozenset({("GET", "/health")})
"""Routes that need no user, even with several users."""
ROLE_FOR = {
    ("PUT", "/radars/{radar_id}/members/{user_id}"): "owner",
    ("DELETE", "/radars/{radar_id}/members/{user_id}"): "viewer",  # leaving; removing someone else needs an owner
}
"""Routes whose role isn't the usual one (viewer to read, editor to write)."""


@dataclasses.dataclass
class Settings:
    database_url: Optional[str] = None
    redis_url: str = "redis://localhost:6379/0"
    api_token: Optional[str] = None
    store_path: Optional[str] = None

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.environ.get("CAROUSEL_DATABASE_URL"),
            redis_url=os.environ.get("CAROUSEL_REDIS_URL", "redis://localhost:6379/0"),
            api_token=os.environ.get("CAROUSEL_API_TOKEN") or None,
            store_path=os.environ.get("CAROUSEL_STORE"),
        )


def create_app(settings: Optional[Settings] = None, *, queue: Any = None,
               zotero: Optional[Callable[[], Any]] = None) -> FastAPI:
    """Build the app. ``queue`` (an ``rq.Queue``) can be injected; tests use one on fakeredis. ``zotero`` makes the
    Zotero client (default: from the environment, read at each request)."""
    from carousel.database import postgres
    from carousel.database.models import Radar

    settings = settings or Settings.from_env()
    engine = postgres.engine(settings.database_url)
    SessionLocal = sessionmaker(engine, expire_on_commit=False)
    if queue is None:
        from redis import Redis
        from rq import Queue

        from carousel.workers.scan import QUEUE

        queue = Queue(QUEUE, connection=Redis.from_url(settings.redis_url))

    def session() -> Iterator[Session]:
        with SessionLocal() as s:
            yield s

    def guard(request: Request, s: Session = Depends(session),
              authorization: Optional[str] = Header(None, description="Bearer token: a user's, or the server's for writes")) -> None:
        """Runs before every route: who is asking, and whether they may touch the radar it names.

        A radar in the path or query needs membership: viewer to read, editor to write, except as in :data:`ROLE_FOR`.
        Routes that name a radar another way (in the body, or through a run, event, or job) check it themselves.
        """
        route = (request.method, request.scope["route"].path.removeprefix(API_PREFIX))
        if route in OPEN_ROUTES:
            return
        token = access.bearer(authorization)
        unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid bearer token",
                                     headers={"WWW-Authenticate": "Bearer"})
        if access.multi_user(s):
            who = access.authenticate(s, token)
            if who is None:
                raise unauthorized
        else:
            if (settings.api_token and request.method != "GET" and route != ("POST", "/radars/proposal")
                    and not hmac.compare_digest(token.encode(), settings.api_token.encode())):
                raise unauthorized
            who = access.Caller(access.LOCAL_USER, access.LOCAL_USER, False)
        request.state.caller = who
        if "radar_id" in request.path_params:
            access.require(s, who, request.path_params["radar_id"],
                           ROLE_FOR.get(route, "viewer" if request.method == "GET" else "editor"))
        for radar_id in request.query_params.getlist("radar_id"):
            access.require(s, who, radar_id)

    app = FastAPI(
        title="CAROUSEL API", version=__version__,
        description="Personalized scientific literature discovery: radars, ranked recommendations with their "
                    "reasons, papers, and feedback. Scores are priorities under a radar's stated configuration, "
                    "not measures of a paper's quality.",
        openapi_url=f"{API_PREFIX}/openapi.json", docs_url=f"{API_PREFIX}/docs", redoc_url=None,
    )
    app.state.settings, app.state.engine, app.state.queue = settings, engine, queue

    def session() -> Iterator[Session]:
        with SessionLocal() as s:
            yield s

    app.router.dependencies.append(Depends(guard))

    @app.exception_handler(access.NotFound)
    async def _not_found(request: Request, exc: access.NotFound):  # noqa: ANN202
        return JSONResponse({"detail": f"not found: {exc}"}, status_code=404)

    @app.exception_handler(access.Forbidden)
    async def _forbidden(request: Request, exc: access.Forbidden):  # noqa: ANN202
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(access.Conflict)
    async def _conflict(request: Request, exc: access.Conflict):  # noqa: ANN202
        return JSONResponse({"detail": str(exc)}, status_code=409)

    def caller(request: Request) -> access.Caller:
        """Who the guard found this request to be from."""
        return request.state.caller

    def job_out(job: Any) -> schemas.JobOut:
        st = job.get_status(refresh=True)
        st = getattr(st, "value", st) or "unknown"
        result = job.return_value() if st == "finished" else None
        error = None
        if st == "failed":
            latest = job.latest_result() if hasattr(job, "latest_result") else None  # RQ >= 1.12
            info = (getattr(latest, "exc_string", None) if latest else None) or getattr(job, "exc_info", None) or ""
            error = (info.strip().splitlines() or ["scan failed"])[-1]
        return schemas.JobOut(
            job_id=job.id, radar_id=(job.meta or {}).get("radar_id"), status=st,
            run_id=(result or {}).get("run_id") if isinstance(result, dict) else None, error=error,
            enqueued_at=job.enqueued_at, started_at=job.started_at, ended_at=job.ended_at,
            status_url=f"{API_PREFIX}/jobs/{job.id}",
        )

    def zotero_call(fn: Callable[[Any], Any]) -> Any:
        """Run ``fn`` with the Zotero client; failures become readable errors (none of them contains the key)."""
        from carousel.connectors import ConnectorError
        from carousel.integrations.zotero import ZoteroClient, ZoteroError, ZoteroNotConfigured, ZoteroSettings

        try:
            return fn(zotero() if zotero else ZoteroClient(ZoteroSettings.from_env()))
        except ZoteroNotConfigured as exc:
            raise HTTPException(503, str(exc)) from None
        except (ZoteroError, ConnectorError) as exc:
            raise HTTPException(502, str(exc)) from None

    def hide_unless_member(s: Session, who: access.Caller, radar_id: Optional[str], what: str) -> None:
        """Answer exactly as if ``what`` didn't exist, unless the caller is a member of its radar."""
        if who.multi_user and (radar_id is None or access.role_of(s, who, radar_id) is None):
            raise access.NotFound(what)

    def zotero_user(who: access.Caller) -> None:
        """The server has one Zotero library, so with several users it is one person's."""
        if who.multi_user and who.user_id != os.environ.get("ZOTERO_USER"):
            raise HTTPException(503, "Zotero is not set up for you on this server (its ZOTERO_USER is someone else or unset)")

    def citation_file(cites: List[Any], fmt: str, name: str) -> Response:
        from carousel.citations import FORMATS, render

        ext, media = FORMATS[fmt]
        return Response(render(cites, fmt), media_type=f"{media}; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.{ext}"'})

    # ---- health ----

    @app.get(f"{API_PREFIX}/health", response_model=schemas.Health, tags=["meta"])
    def health() -> schemas.Health:
        """Whether the API, its database, and its queue are up. Needs no token, even on a server with users."""
        db = queue_state = "ok"
        try:
            with engine.connect() as c:
                c.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - reported, not raised
            db = f"error: {exc.__class__.__name__}"
        try:
            queue.connection.ping()
        except Exception as exc:  # pragma: no cover
            queue_state = f"error: {exc.__class__.__name__}"
        return schemas.Health(status="ok" if db == queue_state == "ok" else "degraded", version=__version__,
                              database=db, queue=queue_state)

    # ---- who is asking ----

    @app.get(f"{API_PREFIX}/me", response_model=schemas.MeOut, tags=["meta"])
    def me(who: access.Caller = Depends(caller)) -> Any:
        """The signed-in user, and whether this server has several."""
        return {"user_id": who.user_id, "name": who.name, "multi_user": who.multi_user}

    # ---- radars ----

    def with_role(s: Session, who: access.Caller, radar: dict) -> dict:
        return {**radar, "role": access.role_of(s, who, radar["radar_id"])}

    @app.get(f"{API_PREFIX}/radars", response_model=List[schemas.RadarOut], tags=["radars"])
    def list_radars(s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """The radars you are a member of (all of them on a single-user server)."""
        return [with_role(s, who, r) for r in services.list_radars(s, access.visible(s, who))]

    @app.post(f"{API_PREFIX}/radars", response_model=schemas.RadarOut, status_code=201, tags=["radars"],
              responses={200: {"description": "Existing radar updated (a new version if the config changed)"}})
    def create_radar(body: schemas.RadarIn, response: Response, s: Session = Depends(session),
                     who: access.Caller = Depends(caller)) -> Any:
        """Create a radar from a config, or update one you can edit (a changed config becomes a new version)."""
        try:
            cfg = RadarConfig.model_validate(body.config)
        except Exception as exc:
            raise HTTPException(422, f"invalid radar config: {exc}") from None
        if cfg.radar_id is None:
            raise HTTPException(422, "config.radar_id is required")
        if who.multi_user and s.get(Radar, cfg.radar_id) is not None:
            if access.role_of(s, who, cfg.radar_id) is None:
                raise HTTPException(409, f"radar ID {cfg.radar_id!r} is taken; choose another")
            access.require(s, who, cfg.radar_id, "editor")
        radar, created = services.upsert_radar(s, cfg, owner_id=who.user_id, schedule=body.schedule)
        s.commit()
        if not created:
            response.status_code = 200
        return with_role(s, who, radar)

    @app.post(f"{API_PREFIX}/radars/proposal", response_model=schemas.ProposalOut, tags=["radars"])
    def propose(body: schemas.ProposalIn, s: Session = Depends(session)) -> Any:
        """Propose a radar config and the exact searches it will run. Saves nothing; approve by POSTing the config."""
        try:
            return services.propose_radar(s, **body.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}", response_model=schemas.RadarOut, tags=["radars"])
    def get_radar(radar_id: str, s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """One radar: its config, schedule, and your role."""
        return with_role(s, who, services.radar_detail(s, radar_id))

    @app.patch(f"{API_PREFIX}/radars/{{radar_id}}", response_model=schemas.RadarOut, tags=["radars"])
    def update_radar(radar_id: str, body: schemas.RadarPatch, s: Session = Depends(session),
                     who: access.Caller = Depends(caller)) -> Any:
        """Set the scan schedule, pause and resume scheduled scans, or set digest recipients. History is never deleted."""
        try:
            out = services.update_radar(s, radar_id, body.model_dump(include=body.model_fields_set))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        s.commit()
        return with_role(s, who, out)

    # ---- sharing ----

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/members", response_model=List[schemas.MemberOut], tags=["sharing"])
    def list_members(radar_id: str, s: Session = Depends(session)) -> Any:
        """Who can see the radar, owners first."""
        return access.members(s, radar_id)

    @app.put(f"{API_PREFIX}/radars/{{radar_id}}/members/{{user_id}}", response_model=List[schemas.MemberOut], tags=["sharing"],
             responses={409: {"description": "It would leave the radar without an owner"}})
    def share(radar_id: str, user_id: str, body: schemas.MemberIn, s: Session = Depends(session)) -> Any:
        """Share the radar with a user, or change their role. Owners only."""
        access.set_member(s, radar_id, user_id, body.role)
        s.commit()
        return access.members(s, radar_id)

    @app.delete(f"{API_PREFIX}/radars/{{radar_id}}/members/{{user_id}}", response_model=List[schemas.MemberOut], tags=["sharing"],
                responses={409: {"description": "The last owner can't leave"}})
    def unshare(radar_id: str, user_id: str, s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """Leave the radar, or (owners) remove someone. Their feedback stops counting from the next scan. The list
        returned is empty after leaving."""
        if user_id != who.user_id:
            access.require(s, who, radar_id, "owner")
        access.remove_member(s, radar_id, user_id)
        s.commit()
        return access.members(s, radar_id) if user_id != who.user_id else []

    # ---- Research Delta ----

    @app.get(f"{API_PREFIX}/events/{{event_id}}", response_model=schemas.EventOut, tags=["research delta"])
    def event(event_id: str, s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """One event with its evidence and the publications it rests on."""
        out = services.get_event(s, event_id)
        hide_unless_member(s, who, out["radar_id"], f"event {event_id!r}")
        return out

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/topics", response_model=schemas.TopicModelOut, tags=["research delta"])
    def topics(radar_id: str, version: Optional[str] = None, s: Session = Depends(session)) -> Any:
        """The radar's topic model (the active one, or a given version): topics, sizes, and the refit mapping."""
        return services.radar_topics(s, radar_id, version)

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/topics/trends", response_model=schemas.TopicTrendsOut,
             tags=["research delta"], responses={501: {"description": "The [trends] extra is not installed"}})
    def topic_trends(radar_id: str, as_of: Optional[dt.datetime] = None, source: Optional[str] = None,
                     s: Session = Depends(session)) -> Any:
        """The trend model for each topic and source, from observations as known at ``as_of`` (default now)."""
        from carousel.intelligence.trends import TrendsUnavailable

        try:
            return services.topic_trends(s, radar_id, as_of, source)
        except TrendsUnavailable as exc:
            raise HTTPException(501, str(exc)) from None

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/topics/series", response_model=schemas.TopicSeriesOut,
             tags=["research delta"])
    def topic_series(radar_id: str, as_of: Optional[dt.datetime] = None, source: Optional[str] = None,
                     s: Session = Depends(session)) -> Any:
        """Weekly topic counts with the field denominator, as known at ``as_of`` (default now; never later data)."""
        return services.topic_series(s, radar_id, as_of, source)

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/graph", response_model=schemas.GraphOut, tags=["explore"])
    def radar_graph(radar_id: str, run_id: Optional[str] = None, as_of: Optional[dt.datetime] = None,
                    s: Session = Depends(session)) -> Any:
        """Explore: a run's papers (the latest by default) and the radar's seed and saved papers, linked by stored
        citations and shared references as observed by ``as_of`` (default now), with each paper's topic."""
        return services.radar_graph(s, radar_id, run_id, as_of)

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/events", response_model=List[schemas.EventOut], tags=["research delta"])
    def events(radar_id: str, run_id: Optional[str] = None, limit: int = Query(100, ge=1, le=500),
               s: Session = Depends(session)) -> Any:
        """What changed: new publications and revisions (corrections, retractions, new versions), newest first."""
        return services.list_events(s, radar_id, run_id, limit)

    # ---- digests ----

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/digest.md", tags=["digests"],
             response_class=PlainTextResponse, responses={200: {"content": {"text/markdown": {}}}})
    def digest_markdown(radar_id: str, run_id: Optional[str] = None, s: Session = Depends(session)) -> Any:
        """A run's digest as Markdown (the latest run by default)."""
        return PlainTextResponse(services.digest_markdown(s, radar_id, run_id), media_type="text/markdown; charset=utf-8")

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/feed.xml", tags=["digests"],
             response_class=PlainTextResponse, responses={200: {"content": {"application/rss+xml": {}}}})
    def digest_feed(radar_id: str, s: Session = Depends(session)) -> Any:
        """RSS 2.0 over the radar's recent runs; each paper appears once."""
        return PlainTextResponse(services.digest_feed(s, radar_id), media_type="application/rss+xml; charset=utf-8")

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/digests", response_model=List[schemas.DigestDelivery], tags=["digests"])
    def digest_deliveries(radar_id: str, limit: int = Query(30, ge=1, le=200), s: Session = Depends(session)) -> Any:
        """Digest deliveries, newest first, failures included with the reason."""
        return services.digest_deliveries(s, radar_id, limit)

    @app.post(f"{API_PREFIX}/radars/{{radar_id}}/digests/email", response_model=List[schemas.DigestDelivery],
              tags=["digests"])
    def send_digest(radar_id: str, run_id: Optional[str] = None, s: Session = Depends(session)) -> Any:
        """Email a run's digest (latest by default) to the radar's recipients now; every attempt is recorded."""
        out = services.send_digest_emails(s, radar_id, run_id)
        s.commit()
        return out

    # ---- runs and jobs ----

    @app.post(f"{API_PREFIX}/radars/{{radar_id}}/runs", response_model=schemas.JobOut, status_code=202,
              tags=["runs"])
    def start_scan(radar_id: str, body: Optional[schemas.ScanRequest] = None, s: Session = Depends(session)) -> Any:
        """Queue a scan and return its job at once; poll `status_url` until it is `finished` or `failed`."""
        from carousel.workers.scan import enqueue_scan

        services.radar_config(s, radar_id)  # 404 if the radar or its config is missing
        body = body or schemas.ScanRequest()
        # Only the scan settings go on the queue: the worker takes the database URL (a credential)
        # and the store path from its own environment, so they never sit in Redis or its logs.
        return job_out(enqueue_scan(queue, radar_id, trigger="manual", **body.model_dump(exclude_none=True)))

    @app.get(f"{API_PREFIX}/jobs/{{job_id}}", response_model=schemas.JobOut, tags=["runs"])
    def get_job(job_id: str, s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """A scan job's status, and its run ID once finished."""
        from rq.exceptions import NoSuchJobError
        from rq.job import Job

        try:
            job = Job.fetch(job_id, connection=queue.connection)
        except NoSuchJobError:
            raise access.NotFound(f"job {job_id!r}") from None
        hide_unless_member(s, who, (job.meta or {}).get("radar_id"), f"job {job_id!r}")
        return job_out(job)

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/runs", response_model=List[schemas.RunSummary], tags=["runs"])
    def list_runs(radar_id: str, limit: int = Query(50, ge=1, le=500), s: Session = Depends(session)) -> Any:
        """The radar's runs, newest first."""
        return services.list_runs(s, radar_id, limit)

    @app.get(f"{API_PREFIX}/runs/{{run_id}}", response_model=schemas.RunDetail, tags=["runs"])
    def get_run(run_id: str, s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """One run as stored: settings, versions, and what each source returned."""
        out = services.get_run(s, run_id)
        hide_unless_member(s, who, out["radar_id"], f"run {run_id!r}")
        return out

    @app.get(f"{API_PREFIX}/runs/{{run_id}}/citations", tags=["citations"], response_class=Response,
             responses={200: {"content": {"text/plain": {}}, "description": "BibTeX, RIS, or CSL-JSON"}})
    def run_citations(run_id: str, format: Literal["bibtex", "ris", "csl"] = "bibtex",
                      s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """A run's recommended papers as a citation file, in rank order."""
        hide_unless_member(s, who, services.get_run(s, run_id)["radar_id"], f"run {run_id!r}")
        return citation_file(services.run_citations(s, run_id), format, run_id)

    # ---- recommendations ----

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/papers", response_model=schemas.RankedPapersOut, tags=["recommendations"])
    def ranked(radar_id: str, run_id: Optional[str] = None, s: Session = Depends(session),
               who: access.Caller = Depends(caller)) -> Any:
        """A run's recommendations in rank order (the latest run by default), with your own feedback on each."""
        return services.ranked_papers(s, radar_id, run_id, who.user_id)

    @app.get(f"{API_PREFIX}/radars/{{radar_id}}/delta", response_model=schemas.DeltaOut, tags=["recommendations"])
    def delta(radar_id: str, s: Session = Depends(session)) -> Any:
        """How the latest run's recommendations differ from the run before: entered, left, and moved."""
        return services.delta(s, radar_id)

    # ---- papers ----

    @app.get(f"{API_PREFIX}/papers", response_model=List[schemas.SearchHit], tags=["papers"])
    def search(q: str = Query(..., min_length=2, description="Full-text search over titles and abstracts"),
               limit: int = Query(20, ge=1, le=100), s: Session = Depends(session)) -> Any:
        """Search the papers this server has collected, for any radar."""
        return services.search_papers(s, q, limit)

    @app.get(f"{API_PREFIX}/papers/{{paper_id}}", response_model=schemas.PaperOut, tags=["papers"])
    def get_paper(paper_id: str, s: Session = Depends(session)) -> Any:
        """One paper: its identifiers, versions, notices, and the source records behind it."""
        return services.paper_detail(s, paper_id)

    @app.get(f"{API_PREFIX}/papers/{{paper_id}}/explanation", response_model=schemas.ExplanationOut, tags=["papers"])
    def explain(paper_id: str, radar_id: Optional[str] = None, run_id: Optional[str] = None,
                s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """Why a paper was recommended: the reasons and scores stored with the run (the latest that has it by default)."""
        return services.explanation(s, paper_id, radar_id, run_id, access.visible(s, who))

    # ---- feedback ----

    @app.get(f"{API_PREFIX}/library", response_model=List[schemas.LibraryItem], tags=["feedback"])
    def library(radar_id: Optional[str] = None, s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """Papers saved by any member across your radars (or one radar), most recently saved first."""
        return services.library(s, radar_id, access.visible(s, who), who.user_id)

    @app.get(f"{API_PREFIX}/library/citations", tags=["citations"], response_class=Response,
             responses={200: {"content": {"text/plain": {}}, "description": "BibTeX, RIS, or CSL-JSON"}})
    def library_citations(format: Literal["bibtex", "ris", "csl"] = "bibtex", radar_id: Optional[str] = None,
                          s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """Saved papers (of all your radars, or one) as a citation file for a reference manager."""
        return citation_file(services.library_citations(s, radar_id, access.visible(s, who)), format, "carousel-library")

    @app.get(f"{API_PREFIX}/integrations/zotero", response_model=schemas.ZoteroStatus, tags=["citations"])
    def zotero_status(who: access.Caller = Depends(caller)) -> Any:
        """Whether you can send saved papers to Zotero from this server."""
        from carousel.integrations.zotero import ZoteroError, ZoteroSettings

        try:
            zotero_user(who)
        except HTTPException as exc:
            return {"configured": False, "reason": exc.detail}
        try:
            z = zotero().settings if zotero else ZoteroSettings.from_env()
        except ZoteroError as exc:
            return {"configured": False, "reason": str(exc)}
        return {"configured": True, "library": z.library, "collection": z.collection}

    @app.post(f"{API_PREFIX}/library/zotero", response_model=schemas.ZoteroPushOut, tags=["citations"],
              responses={502: {"description": "Zotero refused or failed"}, 503: {"description": "Zotero is not set up"}})
    def push_to_zotero(body: Optional[schemas.ZoteroPushIn] = None, s: Session = Depends(session),
                       who: access.Caller = Depends(caller)) -> Any:
        """Send saved papers to the server's Zotero library. Papers already there are matched, not added again;
        nothing in Zotero is deleted."""
        body = body or schemas.ZoteroPushIn()
        if body.radar_id is not None:
            access.require(s, who, body.radar_id)
        zotero_user(who)
        cites = services.library_citations(s, body.radar_id, access.visible(s, who))
        return zotero_call(lambda z: z.push(cites, body.collection).to_dict())

    @app.post(f"{API_PREFIX}/radars/{{radar_id}}/seed-papers/zotero", response_model=schemas.ZoteroSeedsOut,
              tags=["citations"],
              responses={502: {"description": "Zotero refused or failed"}, 503: {"description": "Zotero is not set up"}})
    def seeds_from_zotero(radar_id: str, body: Optional[schemas.ZoteroSeedsIn] = None,
                          s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """Add a Zotero collection's papers (by DOI) to the radar's seed papers, used from its next scan."""
        zotero_user(who)
        out = zotero_call(lambda z: services.add_zotero_seeds(s, radar_id, z, body.collection if body else None))
        s.commit()
        return out

    @app.post(f"{API_PREFIX}/feedback", response_model=schemas.FeedbackOut, status_code=201, tags=["feedback"])
    def feedback(body: schemas.FeedbackIn, s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """Your own feedback. On a shared radar it counts alongside the other members', under your name."""
        access.require(s, who, body.radar_id, "editor")
        out = services.record_feedback(s, radar_id=body.radar_id, paper_id=body.paper_id, action=body.action,
                                       remove=body.remove, user_id=who.user_id)
        s.commit()
        return out

    # ---- Method Transfer judgments (Study C) ----

    def judge(who: access.Caller, annotator: Optional[str]) -> str:
        """With several users, people judge as themselves; a single-user server takes the name given."""
        if who.multi_user:
            return who.user_id
        if not annotator:
            raise HTTPException(422, "annotator is required")
        return annotator

    @app.get(f"{API_PREFIX}/transfers/queue", response_model=schemas.TransferQueueOut, tags=["evaluation"])
    def transfer_queue(annotator: Optional[schemas.Annotator] = None, radar_id: Optional[str] = None,
                       s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """Method Transfers for one annotator to judge. Shows only their own judgments, so annotators stay independent."""
        return services.transfer_queue(s, judge(who, annotator), radar_id, access.visible(s, who))

    @app.post(f"{API_PREFIX}/transfers/judgments", response_model=schemas.TransferJudgmentOut, status_code=201,
              tags=["evaluation"])
    def judge_transfer(body: schemas.TransferJudgmentIn, s: Session = Depends(session),
                       who: access.Caller = Depends(caller)) -> Any:
        """Record a judgment, with the versions that made the hypothesis. Judging again replaces it; both are kept."""
        out = services.judge_transfer(s, **{**body.model_dump(), "annotator": judge(who, body.annotator)},
                                      only=access.visible(s, who))
        s.commit()
        return out

    @app.get(f"{API_PREFIX}/transfers/judgments.json", tags=["evaluation"])
    def transfer_judgments(radar_id: Optional[str] = None, s: Session = Depends(session),
                           who: access.Caller = Depends(caller)) -> dict:
        """Every annotator's judgments, for `carousel eval transfer` (identifiers and labels; no quotes). With several
        users, of the radars you own, so that other judges don't see them."""
        from carousel.evaluation.transfer import to_dataset

        if radar_id is not None:
            access.require(s, who, radar_id, "owner")
        return to_dataset(services.transfer_hypotheses(s, radar_id, access.visible(s, who, "owner")))

    @app.get(f"{API_PREFIX}/transfers/sheet.csv", tags=["evaluation"], response_class=PlainTextResponse,
             responses={200: {"content": {"text/csv": {}}}})
    def transfer_sheet(annotator: Optional[schemas.Annotator] = None, radar_id: Optional[str] = None,
                       s: Session = Depends(session), who: access.Caller = Depends(caller)) -> Any:
        """One annotator's sheet, to judge in a spreadsheet instead; `carousel eval transfer` reads it filled in."""
        from carousel.evaluation.transfer import to_sheet

        return PlainTextResponse(to_sheet(services.transfer_hypotheses(s, radar_id, access.visible(s, who)), judge(who, annotator)),
                                 media_type="text/csv; charset=utf-8")

    return app


def openapi_document(app: Optional[FastAPI] = None) -> dict:
    """The OpenAPI schema, without needing a database or Redis."""
    if app is None:
        class _NoQueue:
            connection = None

        app = create_app(Settings(database_url="postgresql+psycopg://openapi@localhost/openapi"), queue=_NoQueue())
    return app.openapi()
