import ast
import copy
import filecmp
import gzip
import http.server
import json
import logging
import re
import shlex
import socket
import socketserver
import sqlite3
import subprocess
import textwrap
import threading
import time

import pytest

from tests.conftest import FIXTURES_DIR
from tests.fixtures.example_raw import (
    EXAMPLE_CSV_RAW,
    EXAMPLE_JSON_RAW,
    EXAMPLE_LIST_RAW,
    EXAMPLE_MD_RAW,
    EXAMPLE_RECORDS,
    EXAMPLE_TSV_RAW,
)


def test_csv_to_tsv(invoke_cli):
    stdout = invoke_cli(["csv:-", "-o", "tsv:-"], stdin=EXAMPLE_CSV_RAW)
    assert stdout == EXAMPLE_TSV_RAW + "\n"


@pytest.mark.parametrize("ending", [b"", b"\n", b"\r\n"])
@pytest.mark.parametrize("scheme", ["csv", "tsv", "csv.gz", "jsonl"])
def test_append_preserves_record_boundaries(invoke_cli, tmp_path, scheme, ending):
    path = tmp_path / f"totals.{scheme}"
    first = b'{"amount":12}' if scheme == "jsonl" else b"amount\n12"
    original = first + ending
    path.write_bytes(gzip.compress(original) if scheme == "csv.gz" else original)

    invoke_cli(["csv:-", "-o", f"{scheme}:{path}?if_exists=append"], stdin="amount\n34\n")

    data = gzip.decompress(path.read_bytes()) if scheme == "csv.gz" else path.read_bytes()
    assert data.startswith(original)
    expected = [first, b'{"amount":34}'] if scheme == "jsonl" else [b"amount", b"12", b"34"]
    assert data.splitlines() == expected


def test_append_schema_conflict_leaves_last_record_untouched(invoke_cli, tmp_path):
    path = tmp_path / "totals.csv"
    path.write_bytes(b"amount\n12")
    invoke_cli(["csv:-", "-o", f"csv:{path}?append"], stdin="other\n34\n", assert_nonzero_exit_code=True)
    assert path.read_bytes() == b"amount\n12"


def test_tsv_to_csv(invoke_cli):
    stdout = invoke_cli(["tsv:-", "-o", "csv:-"], stdin=EXAMPLE_TSV_RAW)
    assert stdout == EXAMPLE_CSV_RAW + "\n"


def test_markdown_to_csv(invoke_cli):
    stdout = invoke_cli(["md:-", "-o", "csv:-"], stdin=EXAMPLE_MD_RAW)
    assert stdout == EXAMPLE_CSV_RAW + "\n"


def test_csv_to_markdown(invoke_cli):
    stdout = invoke_cli(["csv:-", "-o", "md:-"], stdin=EXAMPLE_CSV_RAW)
    assert stdout == (
        "| id   | name   | date   |\n"
        "|------|--------|--------|\n"
        "| 1    | George | 2023   |\n"
        "| 2    | Steven | 1950   |\n"
        "| 3    | Rachel | 1995   |\n"
    )


def test_markdown_file_inferred_scheme(invoke_cli):
    stdout = invoke_cli([FIXTURES_DIR / "example.md", "-o", "json:-"])
    assert json.loads(stdout) == EXAMPLE_RECORDS


def test_markdown_table_index_and_escaped_pipes(invoke_cli):
    markdown = textwrap.dedent(r"""
        | ignored |
        | --- |
        | yes |

        Some prose between tables.

        | id | note |
        | ---: | --- |
        | 1 | Alpha \| Beta |
        | 2 | `Gamma | Delta` |
    """).strip()
    stdout = invoke_cli(["markdown:-?table_index=1", "-o", "json:-"], stdin=markdown)
    assert json.loads(stdout) == [
        {"id": 1, "note": "Alpha | Beta"},
        {"id": 2, "note": "`Gamma | Delta`"},
    ]


def test_invalid_markdown_table(invoke_cli):
    _, stderr = invoke_cli(
        ["md:-", "-o", "csv:-"],
        stdin="not a table",
        assert_nonzero_exit_code=True,
        capture_stderr=True,
    )
    assert "traceback" not in stderr.lower()
    assert "error" in stderr.lower()
    assert "markdown table" in stderr.lower()


def test_tsv_to_csv_files(tmp_path, invoke_cli):
    invoke_cli([FIXTURES_DIR / "example.tsv", "-o", f"csv://{tmp_path}/test.csv"])
    assert filecmp.cmp(f"{tmp_path}/test.csv", FIXTURES_DIR / "example.csv")


def test_tsv_to_csv_files_inferred_scheme(tmp_path, invoke_cli):
    invoke_cli([FIXTURES_DIR / "example.tsv", "-o", f"{tmp_path}/test.csv"])
    assert filecmp.cmp(f"{tmp_path}/test.csv", FIXTURES_DIR / "example.csv")


def test_tsv_query(invoke_cli):
    stdout = invoke_cli(
        ["tsv:-", "-q", "SELECT COUNT(*) AS count FROM data", "-o", "json:-"],
        stdin=EXAMPLE_TSV_RAW,
    )
    assert json.loads(stdout) == [{"count": 3}]


def test_inferred_numbers_from_ascii_format(invoke_cli):
    stdout = invoke_cli(["tsv:-", "-o", "json:-"], stdin=EXAMPLE_TSV_RAW)
    id_val = json.loads(stdout)[0]["id"]
    assert isinstance(id_val, int)
    assert id_val == 1


@pytest.mark.skip
def test_join(invoke_cli):
    stdout = invoke_cli(
        [
            f"{FIXTURES_DIR / 'example.tsv'} AS tab1, {FIXTURES_DIR / 'example_2.csv'} AS tab2",
            "-F",
            "SELECT name, preference FROM tab1 JOIN tab2 ON tab2.id=tab1.id ORDER BY id",
            "-o",
            "json:-",
        ]
    )
    assert json.loads(stdout) == [
        {"name": "George", "preference": "Strawberry"},
        {"name": "Steven", "preference": "Chocolate"},
        {"name": "Rachel", "preference": "Vanilla"},
    ]

    # tc 'example.tsv AS tab1, example2.tsv AS tab2' \
    # -F 'SELECT name, preference FROM tab1 JOIN tab2 ON tab2.id=tab1.id ORDER BY id'


def test_interactive(tmp_path):
    cmd = ["tableconv"] + [
        str(FIXTURES_DIR / "example.tsv"),
        "-i",
        "-o",
        "asciipretty:-",
    ]
    logging.warning(f"Running cmd `{shlex.join(cmd)}`")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    stdout, _ = proc.communicate("SELECT date FROM DATA WHERE date > '2015'\n", timeout=1)
    stdout_lines = stdout.splitlines()
    assert re.match(r"/.{6}\[\.\.\.\]ixtures/example\.tsv=> ", stdout_lines.pop(0))
    assert stdout_lines.pop(0) == "| date |"
    assert stdout_lines.pop(0) == "+------+"
    assert stdout_lines.pop(0) == "| 2023 |"

    # NOTE: this test is weak because it is not using a real TTY. The interactive mode only needs to work correctly on a
    # real TTY. Here, we should have a linebreak between the end of the query output and the next prompt. However, lack
    # of real TTY in this test can break tableconv and cause it to miss the linebreak. Not strictly a bug, but needs to
    # be fixed so that this test can be completed (TODO).
    # assert stdout_lines.pop(0) == '+------+'
    # assert re.match(r'/.{6}\[\.\.\.\]teractive0/test\.tsv=> ', stdout_lines.pop(0))


# @pytest.mark.skip('Broken')
# def test_interactive_multi_input(tmp_path):
#     proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

#     flag = fcntl.fcntl(proc.stdout.fileno(), fcntl.F_GETFL)
#     fcntl.fcntl(proc.stdout.fileno(), fcntl.F_SETFL, flag | os.O_NONBLOCK)
#     time.sleep(2)
#     stdout = proc.stdout.read().decode()
#     stdout_lines = stdout.splitlines()

#     assert re.match(r'/.{6}\[\.\.\.\]lti_input0/test\.tsv=> ', stdout_lines.pop(0))
#     proc.stdin.write('SELECT date FROM DATA WHERE date > \'2015\'\n'.encode())
#     time.sleep(0.5)
#     stdout = proc.stdout.read().decode()
#     stdout_lines = stdout.splitlines()
#     assert stdout_lines.pop(0) == '+------+'
#     assert stdout_lines.pop(0) == '| date |'
#     assert stdout_lines.pop(0) == '+------+'
#     assert stdout_lines.pop(0) == '| 2023 |'
#     assert stdout_lines.pop(0) == '+------+'

#     assert re.match(r'/.{6}\[\.\.\.\]lti_input0/test\.tsv=> ', stdout_lines.pop(0))
#     proc.stdin.write('SELECT id FROM DATA ORDER BY id DESC\n'.encode())
#     time.sleep(0.5)
#     stdout = proc.stdout.read().decode()
#     stdout_lines = stdout.splitlines()
#     assert stdout_lines.pop(0) == '+----+'
#     assert stdout_lines.pop(0) == '| id |'
#     assert stdout_lines.pop(0) == '+----+'
#     assert stdout_lines.pop(0) == '|  1 |'
#     assert stdout_lines.pop(0) == '|  2 |'
#     assert stdout_lines.pop(0) == '|  3 |'
#     assert stdout_lines.pop(0) == '+----+'

#     proc.stdin.close()
#     proc.wait()
#     assert proc.returncode == 0


def cli_help_output_test_util(invoke_cli, use_subprocess=False):
    stdout = invoke_cli(["-h"], use_subprocess=use_subprocess)
    MINIMUM_SUPPORED_SCHEMES = [
        "csv ",
        "json ",
        "jsonl ",
        "python ",
        "tsv ",
        "xlsx ",
        "ascii",
        "gsheets",
    ]
    for scheme in MINIMUM_SUPPORED_SCHEMES:
        assert scheme in stdout.lower()
    assert "usage" in stdout.lower()
    assert "-o" in stdout.lower()
    assert "://" in stdout.lower()


def test_help(invoke_cli):
    cli_help_output_test_util(invoke_cli)


def test_launch_process(invoke_cli):
    cli_help_output_test_util(invoke_cli, use_subprocess=True)


def test_no_arguments(invoke_cli):
    _, stderr = invoke_cli([], assert_nonzero_exit_code=True, capture_stderr=True)
    assert "traceback" not in stderr.lower()
    assert "usage:" in stderr.lower()
    assert "error" in stderr.lower()
    assert "arguments are required" in stderr.lower()


def test_invalid_filename(invoke_cli):
    _, stderr = invoke_cli(
        ["/tmp/does_not_exist_c3b8c2ecd34a.csv"],
        assert_nonzero_exit_code=True,
        capture_stderr=True,
    )
    assert "traceback" not in stderr.lower()
    assert "error" in stderr.lower()
    assert "does_not_exist_c3b8c2ecd34a.csv" in stderr.lower()
    assert "not found" in stderr.lower() or "no such file" in stderr.lower()


def test_no_data_file(tmp_path, invoke_cli):
    filename = f"{tmp_path}/test.tsv"
    with open(filename, "w") as f:
        f.write("")
    _, stderr = invoke_cli([filename], assert_nonzero_exit_code=True, capture_stderr=True)
    assert "traceback" not in stderr.lower()
    assert "error" in stderr.lower()
    assert "empty" in stderr.lower()


def test_no_data_sqlite3(tmp_path, invoke_cli):
    path = f"{tmp_path}/test.sqlite3"
    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.execute("CREATE TABLE wasd (name TEXT NOT NULL, id INT NOT NULL)")
    conn.close()

    _, stderr = invoke_cli([f"{path}?table=wasd"], assert_nonzero_exit_code=True, capture_stderr=True)
    assert "traceback" not in stderr.lower()
    assert "error" in stderr.lower()
    assert "empty" in stderr.lower()


def test_full_roundtrip_file_adapters(tmp_path, invoke_cli):
    """Go from json -> tsv -> csv -> python -> yaml -> jsonl -> parquet -> xlsx -> json and verify the json at the end
    is semantically identical to the json we started with."""
    urls = [
        "json://-",
        "tsv://-",
        "csv://-",
        "python://-",
        "yaml://-",
        "jsonl://-",
        f"{tmp_path}/test.parquet",
        f"{tmp_path}/test.xlsx",
        "json://-",
    ]
    last_call_stdout = None
    for i, url_b in enumerate(urls[1:]):
        url_a = urls[i]
        if i == 0:
            # Initialize
            stdin = EXAMPLE_JSON_RAW
        else:
            stdin = copy.copy(last_call_stdout)
        last_call_stdout = invoke_cli([url_a, "-o", url_b], stdin=stdin)

    assert json.loads(EXAMPLE_JSON_RAW) == json.loads(last_call_stdout)


def test_sqlite_file_missing_table(tmp_path, invoke_cli):
    _, stderr = invoke_cli(
        ["csv://-", "-o", f"{tmp_path}/db.sqlite3"],
        stdin=EXAMPLE_CSV_RAW,
        assert_nonzero_exit_code=True,
        capture_stderr=True,
    )
    assert "traceback" not in stderr.lower()
    assert "error" in stderr.lower()
    assert "table" in stderr.lower()


def test_sqlite_file_roundtrip(tmp_path, invoke_cli):
    invoke_cli(["csv://-", "-o", f"{tmp_path}/db.sqlite3?table=test"], stdin=EXAMPLE_CSV_RAW)
    stdout = invoke_cli([f"{tmp_path}/db.sqlite3?table=test", "-o", "csv:-"])
    assert stdout == EXAMPLE_CSV_RAW + "\n"


def test_sqlite_nested_values_stored_as_json(tmp_path, invoke_cli):
    raw = json.dumps([{"name": "a", "include": []}, {"name": "b", "include": ["x", "y"]}])
    invoke_cli(["json:-", "-o", f"{tmp_path}/db.sqlite3?table=test"], stdin=raw)
    stdout = invoke_cli([f"{tmp_path}/db.sqlite3?table=test", "-o", "json:-"])
    assert json.loads(stdout) == [{"name": "a", "include": "[]"}, {"name": "b", "include": '["x","y"]'}]


def test_sqlite_roundtrip(tmp_path, invoke_cli):
    invoke_cli(["csv:-", "-o", f"sqlite://{tmp_path}/db.db?table=test"], stdin=EXAMPLE_CSV_RAW)
    stdout = invoke_cli([f"sqlite://{tmp_path}//db.db?table=test", "-o", "csv:-"])
    assert stdout == EXAMPLE_CSV_RAW + "\n"


def test_sqlite_roundtrip_query(tmp_path, invoke_cli):
    invoke_cli(["csv:-", "-o", f"sqlite://{tmp_path}/db.db?table=test"], stdin=EXAMPLE_CSV_RAW)
    stdout = invoke_cli(
        [
            f"sqlite://{tmp_path}//db.db",
            "-q",
            "SELECT * FROM test ORDER BY id ASC",
            "-o",
            "csv:-",
        ]
    )
    assert stdout == EXAMPLE_CSV_RAW + "\n"


def test_sqlite_query_and_filter(tmp_path, invoke_cli):
    invoke_cli(["csv:-", "-o", f"sqlite://{tmp_path}/db.db?table=test"], stdin=EXAMPLE_CSV_RAW)
    stdout = invoke_cli(
        [
            f"sqlite://{tmp_path}//db.db",
            "-q",
            "SELECT * FROM test ORDER BY id ASC",
            "-F",
            "SELECT COUNT(*) as zzzz FROM data WHERE name != 'Steven'",
            "-o",
            "csv:-",
        ]
    )
    assert stdout == "zzzz\n2" + "\n"


def test_array_formats(invoke_cli):
    """Test conversions between the array types: list, jsonarray, csa, and pylist."""
    stdout = invoke_cli(["list:-", "-o", "jsonarray:-"], stdin=EXAMPLE_LIST_RAW)
    assert json.loads(stdout) == ["a", "b", "c"]
    stdout = invoke_cli(["list:-", "-o", "csa:-"], stdin=EXAMPLE_LIST_RAW)
    assert stdout == "a,b,c\n"
    stdout = invoke_cli(["list:-", "-o", "pylist:-"], stdin=EXAMPLE_LIST_RAW)
    assert ast.literal_eval(stdout) == ["a", "b", "c"]
    stdout = invoke_cli(["jsonarray:-", "-o", "list:-"], stdin='["a","b","c"]')
    assert stdout == "a\nb\nc\n"


def test_array_to_table(invoke_cli):
    """Test array (list) to table (json) conversion"""
    stdout = invoke_cli(["list:-", "-o", "json:-"], stdin=EXAMPLE_LIST_RAW)
    assert json.loads(stdout) == [
        {"value": "a"},
        {"value": "b"},
        {"value": "c"},
    ]


def test_table_to_array(invoke_cli):
    """Test table (csv) to to array (csa) conversion"""
    stdout = invoke_cli(["csv:-", "-q", "SELECT name from data", "-o", "csa:-"], stdin=EXAMPLE_CSV_RAW)
    assert stdout == "George,Steven,Rachel\n"


def test_transpose(invoke_cli):
    stdout = invoke_cli([FIXTURES_DIR / "commodities.tsv", "-Q", "select * from transpose(data)", "-o", "tsv:-"])
    assert stdout == open(FIXTURES_DIR / "commodities-transposed.tsv").read()


def _wait_until_accepts_connection(ip, port, polling_interval_s=1.5):
    while True:
        poll_start = time.time()
        try:
            s = socket.create_connection((ip, port), timeout=polling_interval_s)
        except (ConnectionRefusedError, ConnectionResetError, TimeoutError):
            sleep_time = polling_interval_s - (time.time() - poll_start)
            if sleep_time > 0:
                time.sleep(sleep_time)
            continue
        s.close()
        return


def test_fsspec_html_table_extraction(invoke_cli):
    # pre-req: Start a temporary HTTP server in a separate thread
    port = 8763

    class FixturesHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(FIXTURES_DIR), **kwargs)
            self.close_connection = True

    class TCPServer(socketserver.TCPServer):
        allow_reuse_address = True

    httpd = TCPServer(("127.0.0.1", port), FixturesHandler)
    server_thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.05))
    server_thread.daemon = True
    server_thread.start()
    try:
        # Wait for server to start
        _wait_until_accepts_connection("127.0.0.1", port, polling_interval_s=0.05)

        # Test first table extraction
        stdout = invoke_cli([f"http://localhost:{port}/index.html", "-o", "csv:-"])
        assert stdout == "Name,Age\nAlice,25\nBob,30\n"
        # Test second table extraction
        stdout = invoke_cli([f"http://localhost:{port}/index.html?table_index=1", "-o", "csv:-"])
        assert stdout == "Product,Price\nApple,1.99\nBanana,0.99\n"
    finally:
        # Clean up http server
        httpd.shutdown()
        httpd.server_close()
        server_thread.join()
