"""File for all Adapters that are just minimal wrappers of pandas supported io formats"""

import ast
import collections
import io
import logging
import os
import re

import pandas as pd
from pandas.io.common import get_handle

from tableconv.adapters.df.base import Adapter, register_adapter
from tableconv.adapters.df.file_adapter_mixin import FileAdapterMixin, needs_record_separator
from tableconv.exceptions import AppendSchemeConflictError
from tableconv.parameter_parsing_utils import strtobool
from tableconv.uri import parse_uri

logger = logging.getLogger(__name__)


@register_adapter(["csv", "tsv", "csv.gz", "csv.bz2", "csv.xz", "csv.zst"])
class CSVAdapter(FileAdapterMixin, Adapter):
    """
    TODO: param documentation...

    encoding_errors=ignore, encoding_errors=replace, encoding_errors=backslashreplace
    """

    supports_append = True

    @staticmethod
    def load_file(scheme, path, params):
        params["skipinitialspace"] = strtobool(params.get("skipinitialspace", "true"))
        params["sep"] = params.get("sep", "\t" if scheme == "tsv" else ",")
        if "skiprows" in params:
            params["skiprows"] = int(params["skiprows"])
        if "nrows" in params:
            params["nrows"] = int(params["nrows"])
        stringify_cols = False
        if "header" in params:
            params["header"] = ast.literal_eval(str(params["header"]))
            stringify_cols = True
        if "dayfirst" in params:
            params["dayfirst"] = strtobool(params["dayfirst"])
        df = pd.read_csv(path, **params)
        if stringify_cols:
            df.columns = df.columns.astype(str)
        return df

    @staticmethod
    def dump_file(df, scheme, path, params):
        params["index"] = params.get("index", False)
        params["sep"] = params.get("sep", "\t" if scheme == "tsv" else ",")
        if params.pop("if_exists", None) == "append":
            existing_columns = list(pd.read_csv(path, sep=params["sep"], nrows=0).columns)
            if existing_columns != [str(column) for column in df.columns]:
                raise AppendSchemeConflictError(
                    f"Cannot append to {path}, existing schema does not match. "
                    f"(existing: {existing_columns}. new: {list(df.columns)})"
                )
            if df.empty:
                return
            compression = params.pop("compression", "infer")
            needs_separator = needs_record_separator(path, compression)
            with get_handle(
                path, "a", compression=compression, encoding=params.get("encoding"), errors=params.get("errors")
            ) as handles:
                if needs_separator:
                    handles.handle.write(params.get("lineterminator") or os.linesep)
                params["header"] = False
                df.to_csv(handles.handle, **params)
        else:
            df.to_csv(path, **params)


def normalize_pandas_multiindex(df, nesting_sep: str, truncate_redundant_hierarchy: bool) -> None:
    # This function is similar to pandas.json_normalize in that it takes a hierarchical column organization structure
    # and normalizes it such that each header is just one string. Example: the header ('colors', 'red') becomes
    # 'colors.red'
    if not isinstance(df.columns, pd.core.indexes.multi.MultiIndex):
        return

    if truncate_redundant_hierarchy and any(len(column) > 2 for column in df.columns):
        logger.warning(
            "Table hierarchy depth is over 2. Support for accurately truncating redundant header hierarchies"
            "deeper than 2 is not fully implemented"
        )
    if truncate_redundant_hierarchy:
        duplicate_top_headings = [
            heading
            for heading, count in collections.Counter([column[0] for column in df.columns]).items()
            if count >= 2
        ]
    new_columns = []
    for column in df.columns:
        assert isinstance(column, tuple)
        if (
            truncate_redundant_hierarchy
            and column[0] not in duplicate_top_headings
            and all(sub_heading == column[0] for sub_heading in column)
        ):
            # All sub-headings are the same
            new_columns.append(column[0])
        else:
            new_columns.append(nesting_sep.join(column))
    df.columns = new_columns


@register_adapter(["html"])
class HTMLAdapter(FileAdapterMixin, Adapter):
    @staticmethod
    def load_file(scheme, path, params):
        # If your html document has multiple tables in it, specify which one you want via table_index. The first table
        # is table_index=0, second is table_index=1, etc.
        table_index = int(params.pop("table_index", 0))
        nesting_sep = params.pop("nesting_sep", ".")
        truncate_redundant_hierarchy = params.pop("truncate_redundant_hierarchy", "true").lower() == "true"

        # I cannot figure out how to get pandas/tableconv to properly parse <br/> tags as being newlines without
        # monkeypatching/extending pandas. For now, here is a ridiculous and dangerous hack available to you (opt-in) if
        # importing <br/> as newlines is critical for your use case.
        newlines_workaround = params.pop("experimental_parse_br", "false").lower() == "true"
        consider_p_as_break = params.pop("experimental_consider_p_as_break", "false").lower() == "true"
        if newlines_workaround:
            # Replace the breaks with a unique passthrough sentinel value, in the raw HTML.
            NEWLINE_PLACHOLDER = "027eade341cf__NEWLINE_REPLACE_ME__"
            with open(path) as fd:
                data = fd.read()
            data = re.sub(r"\n", "", data)  # counteract pandas doing its newline to space conversion.
            data = re.sub(r"<br\s*?/?>", NEWLINE_PLACHOLDER, data)
            if consider_p_as_break:
                data = re.sub(r"<p\s*?>", NEWLINE_PLACHOLDER, data)
            buffer = io.StringIO()
            buffer.write(data)
            buffer.seek(0)
            df = pd.read_html(buffer, **params)[table_index]
            # Put back in newlines in the place of the passed through sentinel values, within the parsed data frame.
            for dtype, column in zip(df.dtypes, df.columns, strict=False):
                if dtype in ("object", str):
                    df[column] = df[column].str.replace(NEWLINE_PLACHOLDER, "\n", regex=False)
        else:
            df = pd.read_html(path, **params)[table_index]
        normalize_pandas_multiindex(df, nesting_sep, truncate_redundant_hierarchy)
        return df

    @staticmethod
    def dump_text_data(df, scheme, params):
        return df.to_html(**params)


@register_adapter(["xlsx", "xlsm", "xlsb", "odf", "ods", "odt"])
class ExcelAdapter(FileAdapterMixin, Adapter):
    @staticmethod
    def load_file(scheme, path, params):
        params["sheet_name"] = params.get("sheet_name", 0)  # TODO: table naming support - extract it from URI
        return pd.read_excel(path, **params)

    @staticmethod
    def dump_file(df, scheme, path, params):
        params["sheet_name"] = params.get("sheet_name", "Sheet1")  # TODO: table naming support - extract it from URI
        params["index"] = params.get("index", False)
        df.to_excel(path, **params)

    @classmethod
    def load_multitable(cls, uri):
        """Experimental feature. Undocumented. Low Quality."""
        parsed_uri = parse_uri(uri)
        path = os.path.expanduser(parsed_uri.path)
        yield from pd.read_excel(path, **parsed_uri.query, sheet_name=None).items()


@register_adapter(["parquet"])
class ParquetAdapter(FileAdapterMixin, Adapter):
    @staticmethod
    def load_file(scheme, path, params):
        return pd.read_parquet(path, **params)

    @staticmethod
    def _normalize_column_types(df):
        """
        Pandas to_parquet cannot handle derived classes of str, requires literal strings for column names or it can
        output corrupt parquet files or simply crash.
        """
        # example crash log, for reference:
        # TypeError: Expected unicode, got quoted_name
        # Exception ignored in: 'fastparquet.cencoding.write_list'
        # Traceback (most recent call last):
        #   File "fastparquet/writer.py", line 888, in write_simple
        #     foot_size = f.write(fmd.to_bytes())
        df.columns = [str(c) for c in df.columns]

    @staticmethod
    def dump_file(df, scheme, path, params):
        params["index"] = params.get("index", False)
        ParquetAdapter._normalize_column_types(df)
        df.to_parquet(path, **params)


@register_adapter(["h5", "hdf5"])
class HDF5Adapter(FileAdapterMixin, Adapter):
    supports_append = True

    @staticmethod
    def load_file(scheme, path, params):
        return pd.read_hdf(path, **params)

    @staticmethod
    def dump_file(df, scheme, path, params):
        if params.pop("if_exists", None) == "append":
            params["mode"] = "a"
            params["append"] = True
        params.setdefault("mode", "w")
        params.setdefault("key", "data")
        params.setdefault("format", "table")
        df.to_hdf(path, **params)


@register_adapter(["fwf", "fixedwidth"])
class FWFAdapter(FileAdapterMixin, Adapter):
    @staticmethod
    def load_file(scheme, path, params):
        return pd.read_fwf(path, **params)

    @staticmethod
    def dump_text_data(df, scheme, params):
        from tabulate import tabulate

        return tabulate(
            df.values.tolist(),
            list(df.columns),
            tablefmt="plain",
            disable_numparse=True,
        )


@register_adapter(["feather"])
class FeatherAdapter(FileAdapterMixin, Adapter):
    @staticmethod
    def load_file(scheme, path, params):
        return pd.read_feather(path, **params)

    @staticmethod
    def dump_file(df, scheme, path, params):
        params["index"] = params.get("index", False)
        df.to_feather(path, **params)


@register_adapter(["orc"], read_only=True)
class ORCAdapter(FileAdapterMixin, Adapter):
    @staticmethod
    def load_file(scheme, path, params):
        return pd.read_orc(path, **params)


@register_adapter(["dta"])
class StataAdapter(FileAdapterMixin, Adapter):
    @staticmethod
    def load_file(scheme, path, params):
        return pd.read_stata(path, **params)

    @staticmethod
    def dump_file(df, scheme, path, params):
        params["write_index"] = params.get("write_index", False)
        df.to_stata(path, **params)


@register_adapter(["pickledf"])
class PicklePandasAdapter(FileAdapterMixin, Adapter):
    @staticmethod
    def load_file(scheme, path, params):
        return pd.read_pickle(path, **params)

    @staticmethod
    def dump_file(df, scheme, path, params):
        return df.to_pickle(path, **params)
