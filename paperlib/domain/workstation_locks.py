"""Short-lived per-library locks. Never hold the registry mutex during I/O."""
from threading import Lock
from weakref import WeakValueDictionary

_guard = Lock()
_locks = WeakValueDictionary()


def task_lock(store, paper_id, kind):
    # A waiter holds a strong reference, so the lock disappears only after the last user.
    key = (id(store), paper_id, kind)
    with _guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = Lock()
        return lock
