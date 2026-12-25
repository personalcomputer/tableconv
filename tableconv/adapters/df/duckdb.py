import logging
import os
import uuid

from tableconv.adapters.df.base import Adapter, register_adapter
from tableconv.adapters.df.if_exists import resolve_if_exists
from tableconv.exceptions import AppendSchemeConflictError, TableAlreadyExistsError
from tableconv.in_memory_query import execute_user_query, flatten_arrays_for_duckdb
from tableconv.uri import parse_uri

logger = logging.getLogger(__name__)


@register_adapter(["duckdb"])
class DuckDBFileAdapter(Adapter):
    @staticmethod
    def get_example_url(scheme):
        return f"example.{scheme}"

    @classmethod
    def load(cls, uri, query):
        import duckdb

        parsed_uri = parse_uri(uri)
        db_path = os.path.abspath(os.path.expanduser(parsed_uri.path))
        if not os.path.exists(db_path):
            raise FileNotFoundError(f"No such file: {db_path}")
        conn = duckdb.connect(database=db_path)

        if not query:
            table_bame = parsed_uri.query.get("table", parsed_uri.query.get("table_name", "data"))
            # TODO: escape this. Or use some other duckdb->pandas api. Prepared statements won't work.
            # df = conn.execute(f"SELECT * FROM \"{table_bame}\"").fetchdf()
            query = f'SELECT * FROM "{table_bame}"'

        return execute_user_query(conn, query).fetchdf()

    @classmethod
    def dump(cls, df, uri):
        import duckdb

        parsed_uri = parse_uri(uri)
        table_name = parsed_uri.query.get("table", parsed_uri.query.get("table_name", "data"))
        if_exists = resolve_if_exists(parsed_uri.query)
        db_path = os.path.abspath(os.path.expanduser(parsed_uri.path))
        conn = duckdb.connect(database=db_path, read_only=False)

        flatten_arrays_for_duckdb(df)
        temp_table = str(uuid.uuid4().hex)
        conn.register(temp_table, df)
        exists = conn.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE lower(table_name) = lower(?) AND table_schema = current_schema()",
            [table_name],
        ).fetchone()
        select = f'SELECT * FROM "{temp_table}"'
        if not exists:
            conn.execute(f'CREATE TABLE "{table_name}" AS {select}')
        elif if_exists == "replace":
            conn.execute(f'CREATE OR REPLACE TABLE "{table_name}" AS {select}')
        elif if_exists == "append":
            try:
                conn.execute(f'INSERT INTO "{table_name}" BY NAME {select}')
            except (duckdb.BinderException, duckdb.ConversionException) as exc:
                raise AppendSchemeConflictError(*exc.args) from exc
        else:
            raise TableAlreadyExistsError(f"Table {table_name} already exists in {db_path}")
        return db_path
