import logging
import os

from tableconv.adapters.df.base import Adapter, register_adapter
from tableconv.adapters.df.if_exists import resolve_if_exists
from tableconv.exceptions import InvalidLocationReferenceError, InvalidParamsError, TableAlreadyExistsError
from tableconv.uri import URI, parse_uri

logger = logging.getLogger(__name__)


@register_adapter(["iceberg"])
class IcebergAdapter(Adapter):
    """
    URL syntax, the same for reading and writing:
        iceberg://<warehouse path>?catalog_uri=<sqlalchemy url>&table=<name>[&namespace=default]
    Reading also supports skipping the catalog: iceberg://<table directory or .metadata.json file>
    """

    @staticmethod
    def get_example_url(scheme):
        return f"{scheme}:///tmp/warehouse?catalog_uri=sqlite:////tmp/warehouse/catalog.db&table=example"

    @staticmethod
    def _get_path(parsed_uri: URI) -> str:
        path = (parsed_uri.authority or "") + parsed_uri.path
        if not path:
            raise InvalidLocationReferenceError("Please specify a path in the iceberg URL")
        return os.path.abspath(os.path.expanduser(path))

    @staticmethod
    def _get_catalog_and_table_id(parsed_uri: URI):
        from pyiceberg.catalog import load_catalog

        table_name = parsed_uri.query.get("table", parsed_uri.query.get("table_name"))
        if "catalog_uri" not in parsed_uri.query or not table_name:
            raise InvalidParamsError("?catalog_uri and ?table parameters are required")
        namespace = parsed_uri.query.get("namespace", "default")
        catalog = load_catalog(
            namespace,
            type="sql",
            uri=parsed_uri.query["catalog_uri"],
            warehouse=f"file://{IcebergAdapter._get_path(parsed_uri)}",
        )
        return catalog, (namespace, table_name)

    @staticmethod
    def _load_static_table(path: str):
        from pyiceberg.table import StaticTable

        if not path.endswith(".metadata.json"):
            metadata_folder = os.path.join(path, "metadata")
            if not os.path.isdir(metadata_folder):
                raise InvalidLocationReferenceError(
                    f"{path} is not a table directory or .metadata.json file. To load a table from a catalog, pass "
                    "?catalog_uri and ?table"
                )
            path = os.path.join(
                metadata_folder, max(i for i in os.listdir(metadata_folder) if i.endswith(".metadata.json"))
            )
            logger.info(f"Loading table metainfo from {path}")
        return StaticTable.from_metadata(path)

    @staticmethod
    def load(uri, query):
        if query:
            raise InvalidParamsError(
                "Querying is not currently supported for iceberg, no iceberg query engine is available in tableconv. "
                "Use -F instead to load into memory and query with duckdb."
            )
        parsed_uri = parse_uri(uri)
        if "catalog_uri" not in parsed_uri.query:
            return IcebergAdapter._load_static_table(IcebergAdapter._get_path(parsed_uri)).scan().to_pandas()

        from pyiceberg.exceptions import NoSuchTableError

        catalog, table_id = IcebergAdapter._get_catalog_and_table_id(parsed_uri)
        try:
            table = catalog.load_table(table_id)
        except NoSuchTableError as exc:
            raise InvalidLocationReferenceError(str(exc)) from exc
        return table.scan().to_pandas()

    @staticmethod
    def dump(df, uri):
        parsed_uri = parse_uri(uri)
        if_exists = resolve_if_exists(parsed_uri.query)
        catalog, table_id = IcebergAdapter._get_catalog_and_table_id(parsed_uri)

        import pyarrow

        data = pyarrow.Table.from_pandas(df, preserve_index=False)
        catalog.create_namespace_if_not_exists(table_id[0])
        if not catalog.table_exists(table_id):
            catalog.create_table(table_id, schema=data.schema).append(data)
        elif if_exists == "append":
            catalog.load_table(table_id).append(data)
        elif if_exists == "replace":
            catalog.load_table(table_id).overwrite(data)
        else:
            raise TableAlreadyExistsError(f"Table {'.'.join(table_id)} already exists")
