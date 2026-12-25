import json
import os
import socket
import sys
import tempfile
import threading

import pytest

from simkl_mps.players.mpv import MPVIntegration

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="uses a Unix socket")

PROPERTIES = {"time-pos": 1150.0, "duration": 1440.0, "path": "/tv/Show - S01E02.mkv", "working-directory": "/tv"}


@pytest.fixture
def mpv():
    """An MPV stand-in that answers all commands of a connection in one chunk, as MPV can do."""
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:  # socket paths must stay short
        path = os.path.join(folder, "s")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen()

        def serve():
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                with connection:
                    received = b""
                    while received.count(b"\n") < 2:
                        received += connection.recv(4096)
                    answer = b'{"event":"playback-restart"}\n'
                    for line in received.splitlines():
                        command = json.loads(line)
                        answer += json.dumps({"data": PROPERTIES[command["command"][1]], "error": "success",
                                              "request_id": command["request_id"]}).encode() + b"\n"
                    connection.sendall(answer)
                    connection.recv(1)  # until the client disconnects

        threading.Thread(target=serve, daemon=True).start()
        integration = MPVIntegration()
        integration.ipc_path = path
        yield integration
        server.close()


def test_all_answers_in_one_chunk_are_used(mpv):
    # Regression: only the first answer was read and the rest thrown away, so the position was
    # often unknown and the episode never counted as watched.
    for _ in range(3):
        assert mpv.get_position_duration() == (1150.0, 1440.0)
        assert mpv.get_current_filepath() == "/tv/Show - S01E02.mkv"
