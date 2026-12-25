import decimal
import logging
from typing import Any

import pandas as pd

from tableconv.adapters.df.base import Adapter, register_adapter
from tableconv.parameter_parsing_utils import strtobool
from tableconv.uri import parse_uri

logger = logging.getLogger(__name__)


def _to_plain_value(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: _to_plain_value(item) for key, item in value.items()}
    if isinstance(value, (list, set)):
        return [_to_plain_value(item) for item in value]
    return getattr(value, "value", value)  # boto3 wraps binary values in a Binary object


def unwrap_items(items: list[dict]) -> list[dict]:
    from boto3.dynamodb.types import TypeDeserializer

    deserializer = TypeDeserializer()
    return [{key: _to_plain_value(deserializer.deserialize(value)) for key, value in item.items()} for item in items]


@register_adapter(["awsdynamodb"], read_only=True)
class AWSDynamoDBAdapter(Adapter):
    @staticmethod
    def get_example_url(scheme):
        return f"{scheme}://eu-central-1/example_table"

    @staticmethod
    def load(uri, query):
        import boto3

        uri = parse_uri(uri)
        aws_region = uri.authority
        table_name = uri.path.strip("/")

        dynamodb = boto3.client("dynamodb", region_name=aws_region)

        if query:
            result = dynamodb.execute_statement(Statement=query)
            raw_array = result["Items"]
        else:
            logger.info("Sequentially querying DynamoDB scan results...")
            scan_results = dynamodb.get_paginator("scan").paginate(TableName=table_name)
            raw_array = []
            for response in scan_results:
                raw_array.extend(response["Items"])

        # DynamoDB wraps every value in its type, e.g. {"S": "abc"}. ?unwrap_types=true returns plain values.
        if strtobool(uri.query.get("unwrap_types", "false")):
            raw_array = unwrap_items(raw_array)

        return pd.DataFrame.from_records(raw_array)
