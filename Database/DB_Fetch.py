class DbFetch:
    def __init__(self, conn):
        self.conn = conn
    def is_table_empty(self, table_name: str) -> bool:
        with self.conn.cursor() as cur:
            # Returns True if at least 1 row exists, False if empty
            cur.execute(f"SELECT EXISTS (SELECT 1 FROM {table_name} LIMIT 1);")
            has_rows = cur.fetchone()[0]
            return not has_rows
    def fetch_all(self, table_name: str):
        with self.conn.cursor() as cur:
            cur.execute(f"SELECT * FROM {table_name};")
            return cur.fetchall()
