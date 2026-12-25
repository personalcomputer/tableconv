import pandas as pd


def get_json_schema(df: pd.DataFrame) -> dict:
    """Warning: This is just experimental / exploratory. The current implementation is also buggy."""
    # Consider instead using https://github.com/pandas-dev/pandas/blob/v1.3.2/pandas/io/json/_table_schema.py
    from genson import SchemaBuilder

    builder = SchemaBuilder()
    builder.add_schema({"type": "object", "properties": {}})
    for row in df.to_dict(orient="records"):
        builder.add_object(row)
    return builder.to_schema()
