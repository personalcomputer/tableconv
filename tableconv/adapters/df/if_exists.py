from tableconv.exceptions import InvalidParamsError

IF_EXISTS_PARAMS = ("if_exists", "append", "overwrite")


def resolve_if_exists(params: dict[str, str], default: str = "fail") -> str:
    """Resolve the ?if_exists= / ?append / ?overwrite URL params to one of "fail", "append", "replace"."""
    if "if_exists" in params:
        if_exists = "fail" if params["if_exists"] == "error" else params["if_exists"]
    elif "append" in params and params["append"].lower() != "false":
        if_exists = "append"
    elif "overwrite" in params and params["overwrite"].lower() != "false":
        if_exists = "replace"
    else:
        if_exists = default
    if if_exists not in ("fail", "append", "replace"):
        raise InvalidParamsError("valid values for if_exists are append, replace, or fail")
    return if_exists
