"""Cross-process pipeline ownership for a single local AICUT database."""
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path


def _busy(error):
    return getattr(error, 'sqlite_errorcode', 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class ProjectRunLocks:
    """One empty SQLite lock file per project, independent of the content DB.

    An EXCLUSIVE transaction holds an OS lock without writing any data. Closing
    the connection or exiting the process releases it, including abnormal exit.
    Idle files stay in place so two open handles never refer to different files.
    """
    def __init__(self, database_path, group='pipeline'):
        database = Path(database_path).resolve()
        self.directory = database.with_name(f'.{database.name}.{group}-locks')

    def _file(self, project_id):
        key = hashlib.sha256(project_id.encode('utf-8')).hexdigest()
        return self.directory / (key + '.lock')

    def try_acquire(self, project_id):
        self.directory.mkdir(exist_ok=True)
        # Allow a concurrent read-only status query to finish. A long-running
        # worker never holds a transaction on the project's actual database.
        lock = sqlite3.connect(self._file(project_id), timeout=.25, check_same_thread=False)
        try:
            lock.execute('BEGIN EXCLUSIVE')
            return lock
        except sqlite3.OperationalError as error:
            lock.close()
            if _busy(error):
                return None
            raise

    @staticmethod
    def _active(path):
        if not path.is_file():
            return False
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0)) as probe:
            try:
                probe.execute('SELECT count(*) FROM sqlite_master').fetchone()
            except sqlite3.OperationalError as error:
                if _busy(error):
                    return True
                raise
        return False

    def active(self, project_id):
        return self._active(self._file(project_id))

    def any_active(self):
        return any(self._active(path) for path in self.directory.glob('*.lock'))
