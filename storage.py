"""Saves voice chat time to a SQLite file so it survives restarts."""
import sqlite3


class VoiceTimeStore:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS voice_time (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                seconds REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )"""
        )
        self.db.commit()

    def add_many(self, entries):
        """Add time for several members at once: [(guild_id, user_id, seconds), ...]"""
        with self.db:
            self.db.executemany(
                """INSERT INTO voice_time (guild_id, user_id, seconds) VALUES (?, ?, ?)
                ON CONFLICT (guild_id, user_id) DO UPDATE SET seconds = seconds + excluded.seconds""",
                entries,
            )

    def get(self, guild_id, user_id):
        row = self.db.execute(
            "SELECT seconds FROM voice_time WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()
        return row[0] if row else 0.0

    def top(self, guild_id, limit=10):
        return self.db.execute(
            "SELECT user_id, seconds FROM voice_time WHERE guild_id = ? ORDER BY seconds DESC LIMIT ?",
            (guild_id, limit),
        ).fetchall()

    def close(self):
        self.db.close()
