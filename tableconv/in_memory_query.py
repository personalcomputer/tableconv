import logging
import re

import numpy as np
import pandas as pd

from tableconv.exceptions import InvalidQueryError
from tableconv.flattening import log_flattened_columns

logger = logging.getLogger(__name__)

# Convenience functions added to DuckDB's SQL dialect. The unprefixed names are aliases.
SQL_MACROS = {
    ("from_unix", "unix"): "TIMESTAMP '1970-01-01 00:00:00' + to_seconds(value)",
    ("from_iso8601", "iso8601"): "CAST(value AS TIMESTAMP)",
}


def flatten_arrays_for_duckdb(df: pd.DataFrame) -> None:
    """
    I've struggled to make DuckDB support creating columns of arrays. In my attempts, it returns the values always as
    NaN. So, as a workaround, convert all array columns to string.

    The docs aren't clear to me, so my understanding is incomplete. Some references:
    - https://duckdb.org/docs/sql/data_types/nested
    - https://github.com/duckdb/duckdb/issues/1421
    """
    flattened = set()
    for col_name, dtype in zip(df.dtypes.index, df.dtypes, strict=False):
        if dtype == np.dtype("O"):
            # "Object" type. anything non-numeric, or of mixed-type, is type Object in pandas. So we need to further
            # specifically inspect for arrays.
            if df[col_name].apply(lambda x: isinstance(x, list)).any():
                df[col_name] = df[col_name].astype(str)
                flattened.add(col_name)
    log_flattened_columns(flattened, "in-memory query")


def transpose_df(df: pd.DataFrame) -> pd.DataFrame:
    """The first column becomes the header row, and the header row becomes the first column."""
    transposed = df.transpose(copy=True).reset_index()
    transposed.columns = transposed.iloc[0].values
    return transposed.iloc[1:].reset_index(drop=True)


def expand_transpose(dfs: list[tuple[str, pd.DataFrame]], query: str) -> str:
    """
    Replace each `transpose(<table>)` with a reference to a transposed copy of that table, which gets appended to `dfs`.
    A query starting with `transpose(<table>)` selects everything from it.
    """
    tables = {name.lower(): df for name, df in dfs}
    registered = set()

    def replace(match: re.Match) -> str:
        table = (match.group("table") or "").lower()
        if table not in tables:  # A quoted string, or not one of our tables. Leave it as it is.
            return match.group(0)
        transposed_name = f"transposed_{table}_027eade341cf"  # (unique suffix to avoid name conflicts)
        if table not in registered:
            dfs.append((transposed_name, transpose_df(tables[table])))
            registered.add(table)
            logger.debug(f"Expanded `transpose({table})` macro")
        prefix = "SELECT * FROM " if not match.string[: match.start()].strip() else ""
        return f'{prefix}"{transposed_name}"'

    quoted = r""""(?:[^"]|"")*"|'(?:[^']|'')*'"""
    return re.sub(rf"{quoted}|\btranspose\s*\(\s*(?P<table>\w+)\s*\)", replace, query, flags=re.IGNORECASE)


def pre_process(dfs, query) -> tuple:
    """
    Preprocess the SQL query, to allow us to extend the DuckDB query language. Supported extensions:
    - omitting `FROM data` clause
    - omitting `SELECT` verb
    - transpose()

    Warning: this function preprocesses both the query and the dfs, i.e. it actually mutates `dfs` too!
    Warning: this is very poorly implemented! Uses ultra-basic parsing to match parenthesis and find arguments.
    """
    # Expand `transpose()` macro. (Not a DuckDB macro: the output column names depend on the data.)
    query = expand_transpose(dfs, query)

    # infer missing `FROM data``
    if not re.search(r"\bFROM\b", query, re.IGNORECASE):
        post_from_clauses = [r"ORDER\s+BY", "LIMIT", r"GROUP\s+BY", "HAVING", "WHERE"]
        insert_position = len(query)
        for clause in post_from_clauses:
            match = re.search(rf"\b{clause}\b", query, re.IGNORECASE)
            if match and match.start() < insert_position:
                insert_position = match.start()
        query = f"{query[:insert_position]} FROM data {query[insert_position:]}"
        logger.debug("Query was missing any FROM clause. Inferring `FROM data` clause..")

    # infer missing `SELECT`
    if not re.search(r"\bSELECT\b", query, re.IGNORECASE):
        query, select_all = re.subn(r"^\s*FROM\b", "SELECT * FROM", query, flags=re.IGNORECASE)
        if select_all:
            logger.debug("Query was missing any SELECT statement. Inferring `SELECT *` at start of query..")
        else:
            query = f"SELECT {query}"
            logger.debug("Query was missing any SELECT statement. Inferring `SELECT` at start of query..")

    return dfs, query


def execute_user_query(duck_conn, query: str):
    import duckdb

    try:
        return duck_conn.execute(query)
    except (RuntimeError, duckdb.ParserException, duckdb.CatalogException) as exc:
        raise InvalidQueryError(*exc.args) from exc
    except duckdb.BinderException as exc:
        if re.search(r"Referenced column .+ not found in FROM clause!", exc.args[0]):
            raise InvalidQueryError(*exc.args) from exc
        if "No function matches the given name" in exc.args[0]:
            raise InvalidQueryError(*exc.args) from exc
        raise


def query_in_memory(dfs: list[tuple[str, pd.DataFrame]], query: str) -> pd.DataFrame:
    """Warning: Has a side effect of mutating the dfs"""
    import duckdb  # inline import for performance

    duck_conn = duckdb.connect(database=":memory:", read_only=False)
    for names, expression in SQL_MACROS.items():
        for name in names:
            duck_conn.execute(f"CREATE MACRO {name}(value) AS {expression}")
    dfs, query = pre_process(dfs, query)
    for table_name, df in dfs:
        flatten_arrays_for_duckdb(df)
        duck_conn.register(table_name, df)
    logger.debug(f"Running query in duckdb: {query}")
    execute_user_query(duck_conn, query)
    result_df = duck_conn.fetchdf()
    return result_df
