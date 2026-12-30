#!/usr/bin/env python3
"""Safe reading, writing and smart backups of Token Counter's two permanent files (call ledger, conversation archive).

Both can be the only copy of conversations whose raw logs are gone, so:
  * a file that cannot be read is never overwritten: a broken one is set aside and the newest good backup takes its
    place, a temporarily unreadable one is left alone (`Store.writable` is False);
  * a compressed backup is taken at most once a day, and only when something changed;
  * each new backup is compared with the previous one record by record. If records are missing (or lost most of their
    calls), the previous backup becomes a "turning point" and is kept. Once every missing record is back it is an
    ordinary backup again;
  * ordinary backups all stay while together they are small (BUDGET). Above it they are thinned: one a day for a week,
    one a week for a month, one a month for a year, always the newest three.
No network, no background process: it runs inside the normal refresh.
"""
import datetime
import gzip
import json
import os
import re
import tempfile

BUDGET = 100 * 1024 * 1024      # per file kind, compressed
EVERY_S = 24 * 3600
TURNING_MAX_DAYS = 365          # an unresolved turning point goes only when older than this and over the budget
KEEP_NEWEST = 3
BROKEN_KEEP = 2
_NAME = re.compile(r'^(\d{8}T\d{6})\.json\.gz$')


def _now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _stamp(t):
    return t.strftime('%Y%m%dT%H%M%S')


def _time(name):
    m = _NAME.match(name)
    try:
        return datetime.datetime.strptime(m.group(1), '%Y%m%dT%H%M%S') if m else None
    except ValueError:
        return None


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def atomic_write(path, data):
    """Bytes to a private file in one step: a unique temp name (two writers never share one), then rename."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '-', dir=folder)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        _unlink(tmp)
        raise


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8', 'surrogatepass')


class Store:
    """One permanent JSON file (a dict) with its backups.

    records(data) -> {record id: weight}; weight = how much is in it (calls), so an emptied record is noticed too."""

    def __init__(self, path, folder, records):
        self.path, self.folder, self.records = path, folder, records
        self.writable = True
        self.restored = None     # name of the backup the data came from, when the file itself was missing or broken
        self._raw = None

    # ── reading and writing ────────────────────────────────────────────────────────────────────────────────
    def load(self):
        if os.path.islink(self.path):
            self.writable = False
            return {}
        try:
            with open(self.path, 'rb') as f:
                raw = f.read()
        except FileNotFoundError:
            return self._from_backup()
        except OSError:
            # there, but not readable right now (permission, I/O): show the backup, touch nothing
            data = self._from_backup()
            self.writable = False
            return data
        try:
            data = json.loads(raw.decode('utf-8', 'surrogatepass'))
            if not isinstance(data, dict):
                raise ValueError('not an object')
        except ValueError:
            self._set_aside()
            return self._from_backup()
        self._raw = raw
        return data

    def _set_aside(self):
        base = os.path.basename(self.path) + '.broken-'
        folder = os.path.dirname(self.path)
        try:
            os.replace(self.path, os.path.join(folder, base + _stamp(_now())))
        except OSError:
            self.writable = False    # could not be moved: then it must not be overwritten either
            return
        for n in sorted(x for x in os.listdir(folder) if x.startswith(base))[:-BROKEN_KEEP]:
            _unlink(os.path.join(folder, n))

    def _from_backup(self):
        for name in reversed(self.names()):
            data = self.read_backup(name)
            if data is not None:
                self.restored = name
                return data
        return {}

    def save(self, data):
        """Writes only when the content differs from what was read. False: nothing written."""
        if not self.writable:
            return False
        raw = dump(data)
        if raw == self._raw:
            return False
        atomic_write(self.path, raw)
        self._raw = raw
        return True

    # ── backups ────────────────────────────────────────────────────────────────────────────────────────────
    def names(self):
        try:
            return sorted(n for n in os.listdir(self.folder) if _time(n))
        except OSError:
            return []

    def read_backup(self, name):
        if not _time(name):
            return None
        try:
            with gzip.open(os.path.join(self.folder, name), 'rb') as f:
                data = json.loads(f.read().decode('utf-8', 'surrogatepass'))
            return data if isinstance(data, dict) else None
        except (OSError, EOFError, ValueError):
            return None

    def _mark(self, name):
        return os.path.join(self.folder, name[:-len('.json.gz')] + '.missing.json')

    def missing(self, name):
        """Records this backup holds and the current file does not ({id: weight}); None = an ordinary backup."""
        try:
            with open(self._mark(name), encoding='utf-8') as f:
                m = json.load(f)
            return m if isinstance(m, dict) else {}
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return {}        # unreadable mark: still a turning point

    @staticmethod
    def lost(before, now):
        return {k: w for k, w in before.items() if k not in now or now[k] < w * 0.9}

    def backup(self, data, now=None, force=False):
        """Called on each refresh. Returns True when a backup was written."""
        now = now or _now()
        names = self.names()
        if not data or not self.writable:
            return False
        # a clock set back must not stop backups: a "future" newest one counts as old
        if names and not force and 0 <= (now - _time(names[-1])).total_seconds() < EVERY_S:
            return False
        have = self.records(data)
        previous = None
        for n in reversed(names):       # the newest readable one; a broken backup proves nothing
            previous = self.read_backup(n)
            if previous is not None:
                break
        if previous is not None:
            if previous == data:
                return False
            gone = self.lost(self.records(previous), have)
            if gone:
                atomic_write(self._mark(n), dump(gone))
        name = _stamp(now) + '.json.gz'
        atomic_write(os.path.join(self.folder, name), gzip.compress(dump(data), 6))
        if self.read_backup(name) is None:      # never rotate on the strength of a backup that does not read back
            return False
        for n in names:
            m = self.missing(n)
            if m and not self.lost(m, have):
                _unlink(self._mark(n))
        self._rotate(now)
        return True

    def _size(self, name):
        try:
            return os.path.getsize(os.path.join(self.folder, name))
        except OSError:
            return 0

    def _rotate(self, now):
        names = self.names()
        total = sum(self._size(n) for n in names)
        turning = {n for n in names if self.missing(n) is not None}
        keep, slots = set(names[-KEEP_NEWEST:]), set()
        for n in reversed(names):
            t = _time(n)
            age = (now - t).days
            slot = ('d', t.date()) if age < 7 else ('w', t.isocalendar()[:2]) if age < 31 else \
                ('m', t.year, t.month) if age < 365 else None
            if slot and slot not in slots:
                slots.add(slot)
                keep.add(n)
        old_turning = [n for n in names if n in turning and (now - _time(n)).days > TURNING_MAX_DAYS]
        # first what the schedule does not need, then the oldest of the rest, last the year-old turning points
        order = [n for n in names if n not in keep and n not in turning] + \
                [n for n in names if n in keep and n not in turning and n not in names[-KEEP_NEWEST:]] + old_turning
        for n in order:
            if total <= BUDGET:
                break
            total -= self._size(n)
            _unlink(os.path.join(self.folder, n))
            _unlink(self._mark(n))

    def info(self):
        names = self.names()
        turning = [(n, self.missing(n)) for n in names]
        return {'count': len(names), 'bytes': sum(self._size(n) for n in names),
                'latestAt': _time(names[-1]).strftime('%Y-%m-%dT%H:%M:%SZ') if names else None,
                'restored': self.restored,
                'turningPoints': [{'name': n, 'at': _time(n).strftime('%Y-%m-%dT%H:%M:%SZ'), 'missing': len(m)}
                                  for n, m in turning if m is not None]}
