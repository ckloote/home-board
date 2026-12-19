"""home-board: a tiny display board for Muse and local tools.

Two apps share one data directory:

  display_app  - read-only, no auth, plain HTTP on the LAN: the tablet page, and
                 an 800x480 picture of each board for e-ink panels (eink.py)
  api_app      - authenticated write API, run twice:
                   over TLS on 8443 for the tools on the Pi itself, and
                   over plain HTTP on 8091 for Muse, accepting only the muse
                   token (BOARD_API_WRITERS=muse). Muse reaches the LAN only
                   through its sandbox's TLS-intercepting proxy, which can't
                   complete a connection to a self-signed service.

Each writer has its own bearer token and an allowlist of boards. A writer can
read every card on its boards but can only create, change or delete its own,
so Muse can't overwrite what the Sleeper tool posted, and vice versa.

Run:
  uvicorn app:display_app --host 0.0.0.0 --port 8090
  uvicorn app:api_app --host 0.0.0.0 --port 8443 \
      --ssl-keyfile certs/key.pem --ssl-certfile certs/cert.pem
  BOARD_API_WRITERS=muse uvicorn app:api_app --host 0.0.0.0 --port 8091
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import tempfile
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import yaml

import eink
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field, field_validator

DATA_DIR = Path(os.environ.get("BOARD_DATA", "/data"))
CONFIG_PATH = Path(os.environ.get("BOARD_CONFIG", "/config/config.yaml"))
STATIC_DIR = Path(__file__).parent / "static"

NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"
MAX_CARDS_PER_WRITER = 12
MAX_TTL_MINUTES = 60 * 24 * 14  # two weeks
WRITES_PER_MINUTE = 30


# ---------------------------------------------------------------- config ---

class Writer(BaseModel):
    token_sha256: str
    boards: list[str]


class Config(BaseModel):
    boards: list[str]
    writers: dict[str, Writer]


def load_config(path: Path = CONFIG_PATH) -> Config:
    with open(path) as f:
        cfg = Config.model_validate(yaml.safe_load(f))
    for name, w in cfg.writers.items():
        unknown = set(w.boards) - set(cfg.boards)
        if unknown:
            raise ValueError(f"writer {name!r} lists unknown boards: {sorted(unknown)}")
        value = w.token_sha256.strip()
        if value.endswith(" -"):
            raise ValueError(
                f"writer {name!r}: token_sha256 ends in ' -', which is sha256sum's"
                " stdin marker. Keep only the 64 hex characters (pipe through"
                " `cut -d' ' -f1`)."
            )
        if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
            raise ValueError(
                f"writer {name!r}: token_sha256 must be exactly 64 hex characters"
                f" (got {len(value)} characters). Put the hash here, not the token."
            )
    unknown = listener_writers() - set(cfg.writers)
    if unknown:
        raise ValueError(f"BOARD_API_WRITERS names writers not in the config: {sorted(unknown)}")
    return cfg


def listener_writers() -> set[str]:
    """Writers this API process accepts; empty means all.

    The plain-HTTP listener for Muse runs with BOARD_API_WRITERS=muse, so a
    sleeper or clv token is refused there even if someone sends one by mistake.
    Those tokens only ever travel over the TLS listener.
    """
    raw = os.environ.get("BOARD_API_WRITERS", "")
    return {w.strip() for w in raw.split(",") if w.strip()}


_config: Optional[Config] = None


def config() -> Config:
    global _config
    if _config is None:
        _config = load_config()
    return _config


# ----------------------------------------------------------------- models ---

class CardIn(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    body: str = Field(default="", max_length=600)
    items: list[str] = Field(default_factory=list, max_length=12)
    priority: int = Field(default=0, ge=0, le=2)  # 0 normal, 1 highlight, 2 urgent
    ttl_minutes: Optional[int] = Field(default=None, ge=1, le=MAX_TTL_MINUTES)

    @field_validator("items")
    @classmethod
    def _item_length(cls, v: list[str]) -> list[str]:
        for item in v:
            if len(item) > 120:
                raise ValueError("each item must be 120 characters or fewer")
        return v


class Card(CardIn):
    id: str
    source: str
    updated_at: datetime
    expires_at: Optional[datetime] = None


# ---------------------------------------------------------------- storage ---

_lock = threading.Lock()


def _board_file(board: str) -> Path:
    return DATA_DIR / f"{board}.json"


def _read_board(board: str) -> dict[str, dict]:
    path = _board_file(board)
    if not path.exists():
        return {}
    with open(path) as f:
        return json.load(f).get("cards", {})


def _write_board(board: str, cards: dict[str, dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=f".{board}.", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump({"cards": cards}, f, default=str)
    os.replace(tmp, _board_file(board))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _active_cards(board: str) -> list[Card]:
    now = _now()
    cards = [Card.model_validate(c) for c in _read_board(board).values()]
    cards = [c for c in cards if c.expires_at is None or c.expires_at > now]
    cards.sort(key=lambda c: (-c.priority, -c.updated_at.timestamp()))
    return cards


def _purge_expired(board: str) -> None:
    now = _now()
    with _lock:
        cards = _read_board(board)
        keep = {
            k: v for k, v in cards.items()
            if Card.model_validate(v).expires_at is None
            or Card.model_validate(v).expires_at > now
        }
        if len(keep) != len(cards):
            _write_board(board, keep)


# ------------------------------------------------------------------- auth ---

_recent_writes: dict[str, deque] = defaultdict(deque)


def current_writer(authorization: str = Header(default="")) -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "bearer token required")
    digest = hashlib.sha256(token.encode()).hexdigest()
    match = None
    for name, w in config().writers.items():
        if hmac.compare_digest(digest, w.token_sha256.strip().lower()):
            match = name
    if match is None:
        raise HTTPException(401, "unknown token")
    allowed = listener_writers()
    if allowed and match not in allowed:
        raise HTTPException(403, "this token isn't accepted on this port")
    return match


def _check_board(writer: str, board: str) -> None:
    if board not in config().boards:
        raise HTTPException(404, "no such board")
    if board not in config().writers[writer].boards:
        raise HTTPException(403, "this token can't use that board")


def _rate_limit(writer: str) -> None:
    window = _recent_writes[writer]
    now = time.monotonic()
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= WRITES_PER_MINUTE:
        raise HTTPException(429, "too many writes; slow down")
    window.append(now)


BoardName = PathParam(pattern=NAME_PATTERN)
CardId = PathParam(pattern=NAME_PATTERN)


# -------------------------------------------------------------- write API ---

@asynccontextmanager
async def _check_config_at_startup(app: FastAPI):
    """Load the config before serving, so a bad one stops the container with
    its error in `docker compose logs` instead of failing every request."""
    config()
    yield


api_app = FastAPI(
    title="home-board API", docs_url=None, redoc_url=None, lifespan=_check_config_at_startup
)


@api_app.get("/healthz")
def api_health() -> dict:
    return {"ok": True}


@api_app.get("/api/boards")
def list_my_boards(writer: str = Depends(current_writer)) -> dict:
    return {"writer": writer, "boards": config().writers[writer].boards}


@api_app.get("/api/boards/{board}")
def read_board(board: str = BoardName, writer: str = Depends(current_writer)) -> dict:
    _check_board(writer, board)
    return {"board": board, "cards": [c.model_dump(mode="json") for c in _active_cards(board)]}


@api_app.put("/api/boards/{board}/cards/{card_id}")
def put_card(
    card: CardIn,
    board: str = BoardName,
    card_id: str = CardId,
    writer: str = Depends(current_writer),
) -> dict:
    _check_board(writer, board)
    _rate_limit(writer)
    key = f"{writer}.{card_id}"
    now = _now()
    stored = Card(
        **card.model_dump(),
        id=key,
        source=writer,
        updated_at=now,
        expires_at=now + timedelta(minutes=card.ttl_minutes) if card.ttl_minutes else None,
    )
    with _lock:
        cards = _read_board(board)
        mine = [k for k in cards if k.startswith(f"{writer}.")]
        if key not in cards and len(mine) >= MAX_CARDS_PER_WRITER:
            raise HTTPException(409, f"limit of {MAX_CARDS_PER_WRITER} cards per writer per board")
        cards[key] = stored.model_dump(mode="json")
        _write_board(board, cards)
    return {"ok": True, "card": stored.model_dump(mode="json")}


@api_app.delete("/api/boards/{board}/cards/{card_id}")
def delete_card(
    board: str = BoardName,
    card_id: str = CardId,
    writer: str = Depends(current_writer),
) -> dict:
    _check_board(writer, board)
    _rate_limit(writer)
    key = f"{writer}.{card_id}"
    with _lock:
        cards = _read_board(board)
        if key not in cards:
            raise HTTPException(404, "no card with that id from this writer")
        del cards[key]
        _write_board(board, cards)
    return {"ok": True}


@api_app.delete("/api/boards/{board}/cards")
def clear_my_cards(board: str = BoardName, writer: str = Depends(current_writer)) -> dict:
    _check_board(writer, board)
    _rate_limit(writer)
    with _lock:
        cards = _read_board(board)
        keep = {k: v for k, v in cards.items() if not k.startswith(f"{writer}.")}
        removed = len(cards) - len(keep)
        _write_board(board, keep)
    return {"ok": True, "removed": removed}


# ------------------------------------------------------------ display app ---

display_app = FastAPI(
    title="home-board display",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_check_config_at_startup,
)


@display_app.get("/", response_class=HTMLResponse)
def index() -> str:
    links = "".join(f'<li><a href="/b/{b}">{b}</a></li>' for b in config().boards)
    return f"<!doctype html><title>home-board</title><h1>Boards</h1><ul>{links}</ul>"


@display_app.get("/b/{board}")
def board_page(board: str = BoardName) -> FileResponse:
    if board not in config().boards:
        raise HTTPException(404, "no such board")
    return FileResponse(STATIC_DIR / "board.html", media_type="text/html")


@display_app.get("/b/{board}/data.json")
def board_data(board: str = BoardName) -> dict:
    if board not in config().boards:
        raise HTTPException(404, "no such board")
    _purge_expired(board)
    cards = _active_cards(board)
    return {
        "board": board,
        "generated_at": _now().isoformat(),
        "cards": [
            c.model_dump(mode="json", include={"id", "title", "body", "items", "priority",
                                               "source", "updated_at", "expires_at"})
            for c in cards
        ],
    }


@display_app.get("/b/{board}/eink.png")
def board_eink(board: str = BoardName, invert: bool = False) -> Response:
    """The board as an 800x480 black-and-white picture, for an e-ink panel
    that can't run a browser (see eink.py). `?invert=true` swaps black and
    white, for firmware that draws light pixels as ink."""
    if board not in config().boards:
        raise HTTPException(404, "no such board")
    _purge_expired(board)
    cards = [c.model_dump(mode="json") for c in _active_cards(board)]
    png = eink.render(board, cards, _now(), invert=invert)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})
