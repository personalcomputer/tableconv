import json
from typing import Any

import pandas as pd

from tableconv.adapters.df.base import Adapter, register_adapter
from tableconv.adapters.df.file_adapter_mixin import FileAdapterMixin, needs_record_separator
from tableconv.exceptions import InvalidParamsError, SourceParseError


def raw_array_to_df(raw_array, source_label, params, format_label="JSON"):
    """Convert a list of object records (the shared JSON data model used by the json/jsonl/msgpack/har/yaml adapters)
    into a DataFrame, applying element validation and optional flattening via pandas.json_normalize.

    `source_label` is the scheme name used in error messages (e.g. "json", "yaml", "har").
    `format_label` is the type vocabulary used in error messages (e.g. "JSON", "YAML").
    """
    for i, item in enumerate(raw_array):
        if not isinstance(item, dict):
            if isinstance(item, (int, float)):
                json_type = "number"
            elif isinstance(item, str):
                json_type = "string"
            elif isinstance(item, list):
                json_type = "array"
            else:
                json_type = str(type(item))
            raise SourceParseError(
                f"Every element of the input {source_label} must be a {format_label} object. "
                f"(element {i + 1} in input was a {format_label} {json_type})"
            )
    preserve_nesting = params.get("preserve_nesting", "false").lower() == "true"
    nesting_sep = params.get("nesting_sep", ".")
    if preserve_nesting:
        return pd.DataFrame.from_records(raw_array)
    return pd.json_normalize(raw_array, sep=nesting_sep)


def resolve_indent(params):
    if "indent" in params:
        return int(params["indent"])
    return None


def resolve_orient(params):
    return params.get("format_mode", params.get("orient", params.get("mode", "records")))


@register_adapter(["json", "jsonl", "jsonlines", "ldjson", "ndjson"])
class JSONAdapter(FileAdapterMixin, Adapter):
    supports_append = True

    @staticmethod
    def load_file(scheme, path, params):
        if scheme in ("jsonlines", "ldjson", "ndjson"):
            scheme = "jsonl"
        # NOTE: The below is a custom json parser wrapper, alternative to pd.read_json(), in order to let us flatten
        # (b.c. preserve_nesting=False) via json_normalize. It's not obvious why pandas doesn't offer a combined
        # read_json + json_normalize path; possibly a missing flag. The shared raw_array_to_df() helper centralizes
        # the array->DataFrame conversion for all json-data-model adapters (json/jsonl/msgpack/har/...).
        if hasattr(path, "read"):
            raw_json = path.read()
        else:
            raw_json = open(path).read()
        if scheme == "json":
            raw_array = json.loads(raw_json)
            if not isinstance(raw_array, list):
                raise SourceParseError("Input must be a JSON array")
        elif scheme == "jsonl":
            raw_array = []
            for line_number, line in enumerate(raw_json.splitlines()):
                if not line.strip():
                    continue
                try:
                    raw_array.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    # Edit the exception to have a better error message that references the real line number.
                    exc.args = (exc.args[0].replace(": line 1 column", f": line {line_number + 1} column"),)
                    exc.lineno = line_number + 1
                    raise exc
        else:
            raise AssertionError
        return raw_array_to_df(raw_array, scheme, params)

    @staticmethod
    def dump_file(df, scheme, path, params):
        if scheme in ("jsonlines", "ldjson", "ndjson"):
            scheme = "jsonl"

        append = params.pop("if_exists", None) == "append"
        indent = resolve_indent(params)
        unnest = params.get("unnest", "false").lower() == "true"
        orient = resolve_orient(params)
        # `orient` Options are
        #    'split': dict like {'index' -> [index], 'columns' -> [columns], 'data' -> [values]}
        #    'records': list like [{column -> value}, ... , {column -> value}]
        #    'index': dict like {index -> {column -> value}}
        #    'columns': dict like {column -> {index -> value}}
        #    'values': just the values array
        #    'table': dict like {'schema': {schema}, 'data': {data}}
        if scheme == "jsonl" and orient != "records":
            raise InvalidParamsError("?orient must be records for jsonl")
        if unnest:
            if orient != "records":
                raise NotImplementedError("?unnest is only supported with orient=records")
            if scheme != "json":
                raise NotImplementedError("?unnest is not supported with jsonl")

        if unnest:
            records = unnest_df(df, nesting_sep=params.get("nesting_sep", "."))
            if append:
                with open(path) as buf:
                    records = json.load(buf) + records
            with open(path, "w") as buf:
                json.dump(records, buf, default=json_encoder_default, indent=indent)
                buf.write("\n")
            return

        if orient in ["split", "index", "columns"]:
            # Index required. Use first column as index.
            df.set_index(df.columns[0], inplace=True)

        if append and scheme == "json":
            # Serialize via pandas so that dates/NaNs are encoded the same way as in non-append mode.
            records = json.loads(df.to_json(date_format="iso", orient=orient))
            with open(path) as buf:
                records = json.load(buf) + records
            with open(path, "w") as buf:
                json.dump(records, buf, indent=indent)
                buf.write("\n")
        else:
            # `df.to_json` never emits a trailing newline (for `json`; `jsonl`/`lines=True` self-terminates with
            # `\n`), so own the handle and append one inline.
            with open(path, "a" if append else "w", newline="") as buf:
                if append and len(df.index) and needs_record_separator(path):
                    buf.write("\n")
                df.to_json(buf, lines=(scheme == "jsonl"), date_format="iso", indent=indent, orient=orient)
                if scheme == "json":
                    buf.write("\n")


def json_encoder_default(obj):
    if isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    return obj


def unnest_df(df, nesting_sep) -> list[dict]:
    """
    WARNING: extremely inefficient and weak/untested
    """
    # detect if unnesting has a naming conflict
    columns = set(df.columns)
    for column in columns:
        if nesting_sep in column:
            subkeys = column.split(nesting_sep)
            subkeys_materialized = {nesting_sep.join(subkeys[: x + 1]) for x in range(len(subkeys[:-1]))}
            if subkeys_materialized.intersection(columns):
                conflict_col = list(subkeys_materialized.intersection(columns))[0]
                raise ValueError(f'Unnesting key conflict: column "{column}" conflicts with column "{conflict_col}"')
                # TODO: rename the conflict in this case, somewhere.
                # e.g. rename the conflict column to "{name}_unexpanded" or something?
    # unnest
    new_records = []
    records = df.to_dict(orient="records")
    for record in records:
        new_record: dict[str, Any] = dict()
        for key, value in record.items():
            sub_keys = key.split(nesting_sep)
            leaf_key = sub_keys[-1]
            branch = new_record
            for subkey in sub_keys[:-1]:
                if subkey not in branch:
                    branch[subkey] = dict()
                branch = branch[subkey]
            branch[leaf_key] = value
        new_records.append(new_record)
    return new_records


def read_bytes(path) -> bytes:
    if hasattr(path, "read"):
        return getattr(path, "buffer", path).read()  # sys.stdin is a text stream, binary formats need its buffer
    with open(path, "rb") as buf:
        return buf.read()


@register_adapter(["msgpack"])
class MsgpackAdapter(FileAdapterMixin, Adapter):
    """Msgpack shares the JSON data model; load delegates to raw_array_to_df() for validation/normalization.

    TODO: See also: BSON.
    """

    @staticmethod
    def load_file(scheme, path, params):
        import msgpack

        raw_bytes = read_bytes(path)
        raw_array = msgpack.unpackb(raw_bytes)
        if not isinstance(raw_array, list):
            raise SourceParseError("Input must be a JSON array")
        return raw_array_to_df(raw_array, scheme, params)

    @staticmethod
    def dump_file(df, scheme, path, params):
        import msgpack

        records = df.to_dict(orient=params.get("orient", "records"))

        with open(path, "wb") as buf:
            buf.write(msgpack.packb(records))


@register_adapter(["bson"])
class BsonAdapter(FileAdapterMixin, Adapter):
    """BSON shares the JSON data model; load delegates to raw_array_to_df() for validation/normalization.

    A BSON file is a sequence of concatenated BSON documents (the convention used by mongodump). On load, all documents
    are decoded into a list and normalized; on dump, each record is encoded as one BSON document and concatenated.
    """

    @staticmethod
    def load_file(scheme, path, params):
        import bson

        raw_bytes = read_bytes(path)
        raw_array = bson.decode_all(raw_bytes)
        return raw_array_to_df(raw_array, scheme, params)

    @staticmethod
    def dump_file(df, scheme, path, params):
        import bson

        records = df.to_dict(orient=params.get("orient", "records"))
        with open(path, "wb") as buf:
            if isinstance(records, list):
                for record in records:
                    buf.write(bson.encode(record))
            else:
                # Non-records orient yields a single dict; encode it as one document.
                buf.write(bson.encode(records))
