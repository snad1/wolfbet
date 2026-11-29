"""Server-seed nonce budget shared by the lanes that bet on one WolfBet key.

WolfBet keeps one server seed per account and refuses bets once its nonce is
used up ("Max nonce achieved"). Every lane on the key draws from that one pool.
The lanes keep a small JSON ledger per key on the host, add their bets to it at
each session end, and rotate the seed early once the key reaches the smallest
`seed_rotate_at` of its live lanes.

A rotation must never land inside another lane's loss chain, so each lane holds
a shared flock on the key's gate file for the length of its session. The lane
that rotates takes the exclusive lock, which the kernel only grants when no lane
on the key is mid-session. A lane that dies releases its lock with its process.

The ledger functions are pure (dict in, dict out). The file helpers do the I/O;
callers run them at session boundaries only, never per bet.
"""

import json
import os
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

try:
    import fcntl
except ImportError:          # pragma: no cover: non-POSIX hosts run without coordination
    fcntl = None

DEFAULT_ROTATE_AT = 250_000
ROTATION_WAIT_S = 60.0
RETRY_ROTATION_S = 5.0
LANE_STALE_S = 600.0


def available() -> bool:
    """True when the host supports flock, which the coordination needs."""
    return fcntl is not None


def key_path(base: str, key_ref: Optional[str], default_key: str) -> str:
    """Per-key variant of `base`: the main key keeps `base`, any other key gets `.<key>` before the extension."""
    if not key_ref or key_ref == default_key:
        return base
    root, ext = os.path.splitext(base)
    return f"{root}.{key_ref}{ext}"


def key_threshold(data: dict, now: float) -> Optional[int]:
    """Smallest rotate_at above 0 among the lanes seen in the last LANE_STALE_S, else None."""
    values = [
        int(lane["rotate_at"]) for lane in (data.get("lanes") or {}).values()
        if int(lane.get("rotate_at") or 0) > 0 and now - float(lane.get("seen") or 0) <= LANE_STALE_S
    ]
    return min(values) if values else None


def record_session(data: dict, lane: int, epoch: int, bets: int, exact_nonce: Optional[int],
                   rotate_at: int, now: float) -> dict:
    """Add one finished session to the ledger and raise the rotation request when the key is due.

    Bets from a session that began on an older seed are dropped: that seed is gone.
    An exact nonce from WolfBet wins over counting. A ledger with no nonce yet
    (first run on this key) asks for one rotation so the count starts from zero.
    """
    data = dict(data)
    lanes = dict(data.get("lanes") or {})
    entry = dict(lanes.get(str(lane)) or {})
    entry["rotate_at"] = int(rotate_at)
    entry["seen"] = now
    same_seed = int(data.get("epoch") or 0) == int(epoch)
    if same_seed:
        entry["bets"] = int(entry.get("bets") or 0) + int(bets)
        if exact_nonce is not None:
            data["nonce"] = max(int(data.get("nonce") or 0), int(exact_nonce))
        elif data.get("nonce") is not None:
            data["nonce"] = int(data["nonce"]) + int(bets)
    lanes[str(lane)] = entry
    data["lanes"] = lanes
    data.setdefault("epoch", 0)
    threshold = key_threshold(data, now)
    due = threshold is not None and (data.get("nonce") is None or int(data["nonce"]) >= threshold)
    if due and not data.get("pending_since"):
        data["pending_since"] = now
    return data


def rotation_pending(data: dict) -> bool:
    """True while the key waits for an early seed rotation."""
    return bool(data.get("pending_since"))


def rotation_overdue(data: dict, now: float) -> bool:
    """True once a pending rotation has waited ROTATION_WAIT_S for the lanes to drain."""
    since = data.get("pending_since")
    return bool(since) and now - float(since) >= ROTATION_WAIT_S


def may_attempt(data: dict, now: float) -> bool:
    """False for RETRY_ROTATION_S after a failed rotation, so lanes don't hammer the seed endpoint."""
    return now - float(data.get("attempt_at") or 0) >= RETRY_ROTATION_S


def mark_attempt(data: dict, now: float) -> dict:
    """Ledger after a rotation call that WolfBet refused."""
    return {**data, "attempt_at": now}


def mark_rotated(data: dict, now: float) -> dict:
    """Ledger for a fresh seed: next epoch, nonce and per-lane counts back to zero, request cleared."""
    lanes = {k: {**v, "bets": 0} for k, v in (data.get("lanes") or {}).items()}
    return {
        **data, "epoch": int(data.get("epoch") or 0) + 1, "nonce": 0, "lanes": lanes,
        "pending_since": None, "attempt_at": None, "rotated_at": now,
    }


def read_ledger(path: str) -> dict:
    """The ledger, or {} when it is missing or unreadable."""
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


@contextmanager
def locked_ledger(path: str) -> Iterator[list]:
    """Hold the ledger's flock and yield [data]; whatever the caller leaves in [0] is written back."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            raw += chunk
        try:
            data = json.loads(raw.decode()) if raw.strip() else {}
        except ValueError:
            data = {}
        box = [data if isinstance(data, dict) else {}]
        yield box
        out = json.dumps(box[0], separators=(",", ":")).encode()
        os.ftruncate(fd, 0)
        os.pwrite(fd, out, 0)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def update_ledger(path: str, change: Callable[[dict], dict]) -> dict:
    """Apply `change` to the ledger under its lock and return the new ledger."""
    with locked_ledger(path) as box:
        box[0] = change(box[0])
        return box[0]


class SessionGate:
    """The key's gate file: shared while a lane is mid-session, exclusive while one lane rotates."""

    def __init__(self, path: str):
        self.path = path
        self._shared: Optional[int] = None

    @property
    def held(self) -> bool:
        return self._shared is not None

    def enter(self) -> None:
        """Take the shared lock, waiting out a rotation in progress (about a second)."""
        if self._shared is not None:
            return
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
        except OSError:
            os.close(fd)
            raise
        self._shared = fd

    def leave(self) -> None:
        """Drop the shared lock at session end."""
        fd, self._shared = self._shared, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    @contextmanager
    def exclusive(self) -> Iterator[bool]:
        """Yield True while holding the exclusive lock, False when some lane is still mid-session."""
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
