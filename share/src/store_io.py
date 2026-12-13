"""Shared file-locking, atomic persistence, and mtime-keyed read caching."""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

try:
    import fcntl as _fcntl
except ImportError:  # Windows local dev/tests
    _fcntl = None

_WIN_LOCKS_GUARD = threading.Lock()
_WIN_LOCKS: Dict[str, threading.RLock] = {}


def _win_lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _WIN_LOCKS_GUARD:
        lock = _WIN_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _WIN_LOCKS[key] = lock
        return lock


def file_lock(path: Path):
    """Context manager factory: exclusive lock on a sidecar `<path>.lock` file.

    Never creates parent directories: callers that guard state stores rely on
    ENOENT semantics when the state dir is absent.
    """
    lock_path = path.with_suffix(path.suffix + '.lock')

    @contextlib.contextmanager
    def _ctx():
        if _fcntl is None:
            lock = _win_lock_for(lock_path)
            with lock:
                with open(lock_path, 'a', encoding='utf-8'):
                    yield
            return
        fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o660)
        f = os.fdopen(fd, 'a', encoding='utf-8')
        try:
            try:
                os.chmod(lock_path, 0o660)
                if hasattr(os, 'geteuid') and os.geteuid() == 0 and hasattr(os, 'chown'):
                    ref = path.stat() if path.exists() else path.parent.stat()
                    os.chown(lock_path, ref.st_uid, ref.st_gid)
            except OSError:
                pass
            _fcntl.flock(f, _fcntl.LOCK_EX)
            yield
        finally:
            try:
                _fcntl.flock(f, _fcntl.LOCK_UN)
            finally:
                f.close()

    return _ctx()


def _preserve_owner(tmp: Path, target: Path, *, owner_from_parent: bool = False) -> None:
    if not hasattr(os, 'chown'):
        return
    try:
        st = target.parent.stat() if owner_from_parent and not target.exists() else target.stat()
        os.chown(tmp, st.st_uid, st.st_gid)
    except (PermissionError, OSError):
        pass


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    mode: int = 0o640,
    preserve_owner: bool = True,
    owner_from_parent: bool = False,
    owner: Optional[tuple[int, int]] = None,
    fsync: bool = True,
    prefix: str = '.tmp-',
    ensure_dir: bool = True,
) -> None:
    """Write `data` to a unique sibling temp file and atomically replace `path`."""
    if ensure_dir:
        path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix='.tmp', dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            if fsync:
                f.flush()
                os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if owner is not None and hasattr(os, 'chown'):
            try:
                os.chown(tmp, int(owner[0]), int(owner[1]))
            except (PermissionError, OSError):
                pass
        elif preserve_owner:
            _preserve_owner(tmp, path, owner_from_parent=owner_from_parent)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_text(
    path: Path,
    text: str,
    *,
    mode: int = 0o640,
    preserve_owner: bool = True,
    owner_from_parent: bool = False,
    owner: Optional[tuple[int, int]] = None,
    fsync: bool = True,
    prefix: str = '.tmp-',
    ensure_dir: bool = True,
) -> None:
    """UTF-8 text wrapper over `atomic_write_bytes`."""
    atomic_write_bytes(
        path,
        text.encode('utf-8'),
        mode=mode,
        preserve_owner=preserve_owner,
        owner_from_parent=owner_from_parent,
        owner=owner,
        fsync=fsync,
        prefix=prefix,
        ensure_dir=ensure_dir,
    )


def append_jsonl_locked(
    path: Path,
    lines: Sequence[str],
    *,
    rotate_fn: Optional[Callable[[Path], None]] = None,
) -> None:
    """Append lines under the sidecar flock, rotating first when requested."""
    if not lines or not path.parent.exists():
        return
    with file_lock(path):
        if rotate_fn is not None:
            rotate_fn(path)
        existed = path.exists()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
        with os.fdopen(fd, 'a', encoding='utf-8') as f:
            if not existed and os.name == 'posix':
                try:
                    mode = 0o640
                    if hasattr(os, 'geteuid') and os.geteuid() == 0 and hasattr(os, 'chown'):
                        users_sib = path.parent / 'users.json'
                        ref = users_sib.stat() if users_sib.exists() else path.parent.stat()
                        os.chown(path, ref.st_uid, ref.st_gid)
                        if ref.st_uid == 0 and ref.st_gid != 0:
                            mode = 0o660
                    os.chmod(path, mode)
                except OSError:
                    pass
            f.write('\n'.join(lines) + '\n')


class MtimeCache:
    """Thread-safe per-path read cache keyed by (mtime_ns, size)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: Dict[str, tuple[tuple[int, int], Any]] = {}

    @staticmethod
    def _key(path: Path) -> str:
        return str(path.resolve())

    def get_or_load(
        self,
        path: Path,
        loader: Callable[[Path], Any],
        *,
        default: Any = None,
        lock_on_miss: bool = False,
    ) -> Any:
        try:
            st = path.stat()
        except OSError:
            return default() if callable(default) else default
        stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
        pkey = self._key(path)
        with self._lock:
            hit = self._entries.get(pkey)
            if hit is not None and hit[0] == stamp:
                return hit[1]
        if lock_on_miss:
            with file_lock(path):
                try:
                    st = path.stat()
                    stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
                except OSError:
                    return default() if callable(default) else default
                value = loader(path)
        else:
            value = loader(path)
        with self._lock:
            self._entries[pkey] = (stamp, value)
        return value

    def set(self, path: Path, value: Any) -> None:
        try:
            st = path.stat()
        except OSError:
            return
        with self._lock:
            self._entries[self._key(path)] = (
                (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size), value)

    def invalidate(self, path: Optional[Path] = None) -> None:
        with self._lock:
            if path is None:
                self._entries.clear()
            else:
                self._entries.pop(self._key(path), None)
