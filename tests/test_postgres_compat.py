import unittest

from postgres_compat import rewrite


class PostgresSchemaMetadataTests(unittest.TestCase):
    def test_table_info_reads_actual_primary_key_positions(self):
        sql, returns_id = rewrite("PRAGMA table_info(branch_stock)")
        self.assertFalse(returns_id)
        self.assertIn("COALESCE(pk.pk_position,0) AS pk", sql)
        self.assertIn("constraint_type='PRIMARY KEY'", sql)
        self.assertIn("kcu.ordinal_position AS pk_position", sql)
        self.assertNotIn("ordinal_position AS pk FROM information_schema.columns", sql)


if __name__ == "__main__":
    unittest.main()
