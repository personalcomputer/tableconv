import datetime
from unittest import mock

import pandas as pd
import pytest

from tableconv.adapters.df import sumo_logic
from tableconv.exceptions import InvalidParamsError

UTC = datetime.UTC


def dt(day: int, hour: int = 0) -> datetime.datetime:
    return datetime.datetime(2026, 11, day, hour, tzinfo=UTC)


def test_split_time_range_days():
    ranges = sumo_logic.split_time_range(dt(1), dt(4, 12), datetime.timedelta(days=1))
    assert ranges == [(dt(1), dt(2)), (dt(2), dt(3)), (dt(3), dt(4)), (dt(4), dt(4, 12))]


def test_split_time_range_shorter_than_window():
    assert sumo_logic.split_time_range(dt(1), dt(1, 5), datetime.timedelta(days=1)) == [(dt(1), dt(1, 5))]


def test_split_time_range_rejects_nonpositive_window():
    with pytest.raises(InvalidParamsError):
        sumo_logic.split_time_range(dt(1), dt(2), datetime.timedelta(0))


def test_query_sumo_windowed_unions_columns():
    calls = []

    def fake_query(sumo, query, search_from, search_to, by_receipt_time):
        calls.append((search_from, search_to))
        return len(calls)

    frames = {1: pd.DataFrame([{"a": 1}]), 2: pd.DataFrame(), 3: pd.DataFrame([{"a": 3, "b": "x"}])}
    with (
        mock.patch.object(sumo_logic, "query_sumo", side_effect=fake_query),
        mock.patch.object(sumo_logic, "get_sumo_data", side_effect=lambda sumo, job_id: frames[job_id]),
    ):
        df = sumo_logic.query_sumo_windowed(None, "q", dt(1), dt(4), datetime.timedelta(days=1))
    assert calls == [(dt(1), dt(2)), (dt(2), dt(3)), (dt(3), dt(4))]
    assert list(df.columns) == ["a", "b"]
    assert df["a"].tolist() == [1, 3]
    assert pd.isna(df["b"][0]) and df["b"][1] == "x"


def test_load_with_window_param(tmp_path):
    creds = tmp_path / "creds.yaml"
    creds.write_text("access_id: x\naccess_key: y\n")
    with (
        mock.patch.object(sumo_logic, "CREDENTIALS_FILE_PATH", str(creds)),
        mock.patch.object(sumo_logic, "SumoLogicClient"),
        mock.patch.object(sumo_logic, "query_sumo", return_value="job"),
        mock.patch.object(sumo_logic, "get_sumo_data", return_value=pd.DataFrame([{"a": 1}])),
    ):
        df = sumo_logic.SumoLogicAdapter.load(
            "sumologic://?from=2026-11-01T00:00:00Z&to=2026-11-15T00:00:00Z&window=86400", "q"
        )
        assert len(df) == 14
        assert sumo_logic.query_sumo.call_count == 14


def test_load_without_window_is_single_query(tmp_path):
    creds = tmp_path / "creds.yaml"
    creds.write_text("access_id: x\naccess_key: y\n")
    with (
        mock.patch.object(sumo_logic, "CREDENTIALS_FILE_PATH", str(creds)),
        mock.patch.object(sumo_logic, "SumoLogicClient"),
        mock.patch.object(sumo_logic, "query_sumo", return_value="job"),
        mock.patch.object(sumo_logic, "get_sumo_data", return_value=pd.DataFrame([{"a": 1}])),
    ):
        df = sumo_logic.SumoLogicAdapter.load("sumologic://?from=2026-11-01T00:00:00Z&to=2026-11-15T00:00:00Z", "q")
        assert len(df) == 1
        assert sumo_logic.query_sumo.call_count == 1


def test_load_rejects_datetime_window(tmp_path):
    creds = tmp_path / "creds.yaml"
    creds.write_text("access_id: x\naccess_key: y\n")
    with (
        mock.patch.object(sumo_logic, "CREDENTIALS_FILE_PATH", str(creds)),
        mock.patch.object(sumo_logic, "SumoLogicClient"),
    ):
        with pytest.raises(InvalidParamsError):
            sumo_logic.SumoLogicAdapter.load("sumologic://?from=2026-11-01T00:00:00Z&window=2026-11-02T00:00:00Z", "q")
