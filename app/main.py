import json
import logging
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse

from app import embeddings, stats
from app.capture import capture_note, delete_note, import_notes
from app.config import get_settings
from app.db import EmbeddingConfigMismatch, cursor, get_conn, run_migrations
from app.mcp_server import new_session_manager
from app.retrieval import search
from app.spaces import delete_space, list_spaces, normalize_space

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    run_migrations()
    stats.prune()
    settings = get_settings()
    if settings.embedding_provider == "local" and settings.embedding_warmup:
        # Daemon thread: a ~1 GB first-time download must not block startup or keep shutdown waiting.
        threading.Thread(target=embeddings.warm_up, name="embedding-warmup", daemon=True).start()
    app.state.mcp_manager = new_session_manager()
    async with app.state.mcp_manager.run():
        yield


# No /docs, /redoc or /openapi.json: they would be the only unauthenticated routes besides health.
app = FastAPI(title="gsnote", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(EmbeddingConfigMismatch)
def embedding_mismatch_handler(request: Request, exc: EmbeddingConfigMismatch):
    return JSONResponse({"detail": str(exc)}, status_code=503)


def require_api_token(authorization: str | None = Header(default=None)) -> None:
    settings = get_settings()
    if not settings.api_token:
        raise HTTPException(status_code=503, detail="HTTP API disabled: set API_TOKEN to enable it")
    expected = f"Bearer {settings.api_token}"
    # Bytes: compare_digest raises TypeError on non-ASCII str, which would be a 500 instead of a 401.
    if authorization is None or not secrets.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")


class MCPEndpoint:
    """ASGI endpoint for the MCP server: same bearer token as the API, then the session manager."""

    async def __call__(self, scope, receive, send) -> None:
        request = Request(scope, receive)
        try:
            require_api_token(request.headers.get("authorization"))
        except HTTPException as e:
            await JSONResponse({"detail": e.detail}, status_code=e.status_code)(scope, receive, send)
            return
        await request.app.state.mcp_manager.handle_request(scope, receive, send)


app.add_route("/mcp", MCPEndpoint())


@app.get("/health")
def health():
    get_conn()  # ensures DB connection is alive
    return {"status": "ok"}


@app.get("/ready")
def ready():
    # Separate from /health so a slow model download takes the pod out of rotation without killing it.
    if embeddings.model_ready():
        return {"status": "ready"}
    return JSONResponse({"status": "loading"}, status_code=503)


class CaptureRequest(BaseModel):
    content: str
    source: str = "user"
    space: str = "default"
    category: str = "note"


@app.post("/capture", dependencies=[Depends(require_api_token)])
def capture_endpoint(req: CaptureRequest):
    try:
        return capture_note(req.content, source=req.source, space=req.space, category=req.category)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


class SearchResponse(BaseModel):
    notes: list[dict]


@app.get("/search", response_model=SearchResponse, dependencies=[Depends(require_api_token)])
def search_endpoint(
    q: str | None = None,
    space: list[str] | None = Query(None),  # repeat to match any of several
    category: list[str] | None = Query(None),
    since: str | None = None,
    until: str | None = None,
    top_k: int | None = None,
    broad: bool = False,
):
    try:
        notes = search(q, space=space, category=category, since=since, until=until, top_k=top_k,
                       gate=False if broad else None, caller="http")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"notes": notes}


class SearchRequest(BaseModel):
    q: str | None = None
    space: list[str] | None = None
    category: list[str] | None = None
    since: str | None = None
    until: str | None = None
    top_k: int | None = None
    broad: bool = False


@app.post("/search", response_model=SearchResponse, dependencies=[Depends(require_api_token)])
def search_post_endpoint(req: SearchRequest):
    # GET /search with the query in the body instead: URLs end up in access logs, and the prompt
    # hook sends whole user prompts.
    return search_endpoint(**req.model_dump())


@app.get("/spaces", dependencies=[Depends(require_api_token)])
def spaces_endpoint():
    return list_spaces()


@app.delete("/spaces/{space}", dependencies=[Depends(require_api_token)])
def delete_space_endpoint(space: str):
    try:
        name = normalize_space(space)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    count = delete_space(name)
    if not count:
        raise HTTPException(status_code=404, detail=f"No notes in space {name!r}")
    return {"space": name, "deleted": count}


@app.get("/stats", dependencies=[Depends(require_api_token)])
def stats_endpoint(days: int = Query(30, ge=1, le=stats.RETENTION_DAYS), space: str | None = None):
    try:
        return stats.compute(days, normalize_space(space) if space else None)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.delete("/notes/{note_id}", dependencies=[Depends(require_api_token)])
def delete_endpoint(note_id: str):
    if not delete_note(note_id):
        raise HTTPException(status_code=404, detail="Note not found")
    return {"deleted": note_id}


@app.get("/export", dependencies=[Depends(require_api_token)])
def export_endpoint():
    # Admin surface: behind API_TOKEN, exports every space.
    with cursor() as cur:
        rows = cur.execute(
            "SELECT id, content, category, source, space, created_at, updated_at"
            " FROM notes ORDER BY created_at"
        ).fetchall()
    payload = {
        "version": 2,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "notes": [dict(row) for row in rows],
    }
    return Response(
        content=json.dumps(payload, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="gsnote-export.json"'},
    )


@app.post("/import", dependencies=[Depends(require_api_token)])
def import_endpoint(payload: dict = Body(...)):
    try:
        return import_notes(payload)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
