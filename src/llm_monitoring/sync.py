"""Phase 2c: copies new and changed steps from Langfuse into the store."""
import time

DAY = 86400
# Each window takes at least one request, and Langfuse's free plan allows 30 a minute. A window that
# fails is read again from its start.
WINDOW = 7 * DAY
CLOCK_SKEW = 300  # accept steps from applications whose clock is a little ahead


class SyncError(Exception):
    pass


class Sync:
    def __init__(self, store, fetch_page, *, overlap_seconds, backfill_seconds, retention_seconds, clock=time.time):
        self._store = store
        self._fetch_page = fetch_page
        self._overlap = overlap_seconds
        self._backfill = backfill_seconds
        self._retention = retention_seconds
        self._clock = clock

    def run_once(self):
        """Bring the store up to date and return how many steps were read."""
        now = self._clock()
        position = self._store.get("position")
        if position is None:
            start = now - self._backfill
            # Runs that began just before the first sync are missing their root step for good.
            self._store.set("complete_from", start + self._overlap)
        else:
            # Steps are filed under their start time but arrive when they end, so look back.
            start = min(position, now) - self._overlap
        count = 0
        while start < now:
            end = min(start + WINDOW, now)
            count += self._copy(start, end + CLOCK_SKEW if end == now else end)
            self._store.set("position", end)  # only after every page of the window is saved
            start = end
        self._store.delete_runs_before(now - self._retention)
        self._store.set("last_sync", now)
        return count

    def _copy(self, since, until):
        count, cursor, seen = 0, None, set()
        while True:
            steps, cursor = self._fetch_page(since, until, cursor)
            self._store.save_steps(steps)
            count += len(steps)
            if cursor is None:
                return count
            if cursor in seen:
                raise SyncError("Langfuse returned the same page cursor twice")
            seen.add(cursor)
