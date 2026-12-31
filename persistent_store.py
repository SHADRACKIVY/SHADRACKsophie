"""PostgreSQL-backed dictionary for MONTEZ sessions and CSRF tokens."""
import json
from collections.abc import MutableMapping
import psycopg
from psycopg.rows import dict_row

class PersistentDict(MutableMapping):
    def __init__(self, database_url, namespace):
        self.database_url=database_url
        self.namespace=namespace

    def __getitem__(self, key):
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            row=conn.execute(
                "SELECT value FROM montez_runtime_kv WHERE namespace=%s AND key=%s",
                (self.namespace,str(key))
            ).fetchone()
        if row is None:
            raise KeyError(key)
        return row["value"]

    def __setitem__(self, key, value):
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "INSERT INTO montez_runtime_kv(namespace,key,value,updated_at) "
                "VALUES(%s,%s,%s::jsonb,NOW()) ON CONFLICT(namespace,key) "
                "DO UPDATE SET value=EXCLUDED.value,updated_at=NOW()",
                (self.namespace,str(key),json.dumps(value))
            )

    def setdefault(self, key, default=None):
        """Atomically create/read a value shared by concurrent server requests."""
        key = str(key)
        encoded = json.dumps(default)
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            conn.execute(
                "INSERT INTO montez_runtime_kv(namespace,key,value,updated_at) "
                "VALUES(%s,%s,%s::jsonb,NOW()) ON CONFLICT(namespace,key) DO NOTHING",
                (self.namespace, key, encoded)
            )
            row = conn.execute(
                "SELECT value FROM montez_runtime_kv WHERE namespace=%s AND key=%s",
                (self.namespace, key)
            ).fetchone()
        return row["value"] if row is not None else default

    def __delitem__(self, key):
        with psycopg.connect(self.database_url) as conn:
            cur=conn.execute(
                "DELETE FROM montez_runtime_kv WHERE namespace=%s AND key=%s",
                (self.namespace,str(key))
            )
            if cur.rowcount == 0:
                raise KeyError(key)

    def __iter__(self):
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            rows=conn.execute(
                "SELECT key FROM montez_runtime_kv WHERE namespace=%s",
                (self.namespace,)
            ).fetchall()
        return iter([row["key"] for row in rows])

    def __len__(self):
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            row=conn.execute(
                "SELECT COUNT(*) AS n FROM montez_runtime_kv WHERE namespace=%s",
                (self.namespace,)
            ).fetchone()
        return int(row["n"])

    def __contains__(self, key):
        with psycopg.connect(self.database_url) as conn:
            row=conn.execute(
                "SELECT 1 FROM montez_runtime_kv WHERE namespace=%s AND key=%s",
                (self.namespace,str(key))
            ).fetchone()
        return row is not None
