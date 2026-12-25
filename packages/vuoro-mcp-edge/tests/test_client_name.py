"""The shell's request log can tell the edge apart from other httpx callers."""

from importlib.metadata import version

import pytest

from vuoro_mcp_edge.record_tools import RecordShellClient
from vuoro_mcp_edge.work_source import ShellWorkSource


@pytest.mark.parametrize("build", [
    lambda: ShellWorkSource(),
    lambda: RecordShellClient(base_url="http://127.0.0.1:1", timeout=1),
])
def test_each_upstream_client_states_the_edge_name_and_version(build):
    assert build()._client.headers["User-Agent"] == f"vuoro-mcp-edge/{version('vuoro-mcp-edge')}"
