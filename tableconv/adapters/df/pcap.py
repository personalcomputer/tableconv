import json
import os
import subprocess
import sys
from io import IOBase

import pandas as pd

from tableconv.adapters.df.base import Adapter, register_adapter
from tableconv.adapters.df.file_adapter_mixin import FileAdapterMixin
from tableconv.exceptions import InvalidParamsError
from tableconv.uri import parse_uri


@register_adapter(["pcap", "pcapng"], read_only=True)
class PcapAdapter(FileAdapterMixin, Adapter):
    @classmethod
    def load(cls, uri: str, query: str | None) -> pd.DataFrame:
        parsed_uri = parse_uri(uri)
        if parsed_uri.authority == "-" or parsed_uri.path == "-" or parsed_uri.path == "/dev/fd/0":
            path: str | IOBase = sys.stdin  # type: ignore[assignment]
        else:
            path = os.path.expanduser(parsed_uri.path)
        params = parsed_uri.query

        impl = params.get("implementation", params.get("impl", "tshark"))
        if impl != "tshark":
            raise InvalidParamsError("the only valid option for ?impl= is tshark")
        records = tshark_load("-" if path is sys.stdin else path, query)  # type: ignore[arg-type]
        return pd.json_normalize(records)


def walk_pcap_dict(new_record, data):
    for key, value in data.items():
        if key.startswith("_ws."):
            continue
        if isinstance(value, dict):
            walk_pcap_dict(new_record, value)
            continue
        new_record[key] = value


def tshark_load(path, query=None):
    query_args = ["-Y", query] if query else []
    proc = subprocess.run(
        ["tshark", "-N", "dnN", "-r", path, "-T", "json"] + query_args, capture_output=True, check=True, text=True
    )
    records = []
    for record in json.loads(proc.stdout):
        new_record = {}
        walk_pcap_dict(new_record, record["_source"]["layers"])
        records.append(new_record)
    return records
