import json
from pathlib import Path

import psycopg2


class DBInititate:
    def __init__(self, db_url: str):
        self.db_url = db_url

    def initiate_db(self):
        try:
            connection = psycopg2.connect(self.db_url)
            connection.close()
            print("Database connection successful.")
            return True
        except psycopg2.Error as error:
            print(f"Database connection failed: {error}")
            return False

    def initate_db(self):
        return self.initiate_db()

    def define_schema(self):
        schema_path = Path(__file__).with_name("Db_schema.json")

        try:
            with schema_path.open("r", encoding="utf-8") as file:
                schema = json.load(file)

            connection = psycopg2.connect(self.db_url)
            try:
                with connection:
                    with connection.cursor() as cursor:
                        for statement in schema["sql"]:
                            cursor.execute(statement)
            finally:
                connection.close()

            print("Database schema created successfully.")
            return True
        except (json.JSONDecodeError, KeyError, OSError) as error:
            print(f"Could not read the database schema: {error}")
            return False
        except psycopg2.Error as error:
            print(f"Database schema creation failed: {error}")
            return False