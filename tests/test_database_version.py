"""Schema versioning: pre-upgrade backup, restore on failure, newer DB refused."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from backend import database as database_module
from backend.database import SCHEMA_VERSION, Database, DatabaseVersionError


def user_version(path):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute('PRAGMA user_version').fetchone()[0]


def columns(path, table):
    with closing(sqlite3.connect(path)) as connection:
        return {row[1] for row in connection.execute(f'PRAGMA table_info({table})')}


def make_old_database(path):
    """A database as an unversioned AICUT left it: version 0, one later column missing, one project."""
    db = Database(path)
    db.create_project({'file_path': 'old-source.mp4'})
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('ALTER TABLE upload_jobs DROP COLUMN thumbnail_uploaded_at')
        connection.execute('PRAGMA user_version = 0')
        connection.commit()


class DatabaseVersionTest(unittest.TestCase):
    def test_new_database_gets_current_version_without_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'aicut.db'
            db = Database(path, upgrade_backup_directory=Path(folder) / 'backups')
            self.assertEqual(user_version(path), SCHEMA_VERSION)
            self.assertIsNone(db.upgrade_backup)
            self.assertFalse((Path(folder) / 'backups').exists())
            self.assertIsNone(Database(path, upgrade_backup_directory=Path(folder) / 'backups').upgrade_backup)

    def test_old_database_is_backed_up_then_upgraded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'aicut.db'
            make_old_database(path)
            db = Database(path, upgrade_backup_directory=Path(folder) / 'backups')
            self.assertEqual(user_version(path), SCHEMA_VERSION)
            self.assertIn('thumbnail_uploaded_at', columns(path, 'upload_jobs'))
            backup = Path(db.upgrade_backup)
            self.assertRegex(backup.name, rf'^pre-upgrade-v0-to-v{SCHEMA_VERSION}-.*\.sqlite3$')
            self.assertEqual(user_version(backup), 0)
            self.assertNotIn('thumbnail_uploaded_at', columns(backup, 'upload_jobs'))
            with closing(sqlite3.connect(backup)) as connection:
                self.assertEqual(connection.execute('SELECT file_path FROM projects').fetchall(), [('old-source.mp4',)])
            # Opening again does not make another backup.
            Database(path, upgrade_backup_directory=Path(folder) / 'backups')
            self.assertEqual(len(list((Path(folder) / 'backups').iterdir())), 1)

    def test_failed_upgrade_restores_the_previous_database(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'aicut.db'
            make_old_database(path)

            def broken(connection):
                connection.execute("UPDATE projects SET file_path='damaged.mp4'")
                connection.commit()
                raise sqlite3.OperationalError('simulated failure')
            with patch.dict(database_module.MIGRATIONS, {1: broken}):
                with self.assertRaisesRegex(DatabaseVersionError, '되돌렸습니다') as error:
                    Database(path, upgrade_backup_directory=Path(folder) / 'backups')
            self.assertIn(f'pre-upgrade-v0-to-v{SCHEMA_VERSION}', str(error.exception))
            self.assertEqual(user_version(path), 0)
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute('SELECT file_path FROM projects').fetchall(), [('old-source.mp4',)])
            self.assertNotIn('thumbnail_uploaded_at', columns(path, 'upload_jobs'))
            # The next start upgrades normally.
            Database(path, upgrade_backup_directory=Path(folder) / 'backups')
            self.assertEqual(user_version(path), SCHEMA_VERSION)

    def test_database_from_a_newer_app_is_refused_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'aicut.db'
            Database(path)
            with closing(sqlite3.connect(path)) as connection:
                connection.execute(f'PRAGMA user_version = {SCHEMA_VERSION + 1}')
                connection.commit()
            before = path.read_bytes()
            with self.assertRaisesRegex(DatabaseVersionError, '더 새 버전'):
                Database(path, upgrade_backup_directory=Path(folder) / 'backups')
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(user_version(path), SCHEMA_VERSION + 1)


if __name__ == '__main__':
    unittest.main()
