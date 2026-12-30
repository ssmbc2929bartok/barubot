"""テストの土台: Firestore エミュレータ。"""

import contextlib
import os
import shutil
import signal
import socket
import subprocess
import time
import urllib.request
from collections.abc import Iterator

import pytest
from google.cloud import firestore

PROJECT_ID = "demo-barubot"
EMULATOR_PORT = 8681
EMULATOR_HOST = f"localhost:{EMULATOR_PORT}"
STARTUP_TIMEOUT_SECONDS = 60


def _wait_for_emulator(process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pytest.fail(f"Firestore エミュレータが終了した(終了コード {process.returncode})")
        try:
            with socket.create_connection(("localhost", EMULATOR_PORT), timeout=1):
                return
        except OSError:
            time.sleep(0.5)
    pytest.fail(f"Firestore エミュレータに {STARTUP_TIMEOUT_SECONDS} 秒以内につながらない")


def _stop(process: subprocess.Popen[bytes]) -> None:
    # gcloud は子プロセス(Java)を起動するので、プロセスグループごと止める
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


@pytest.fixture(scope="session")
def firestore_emulator() -> Iterator[str]:
    """エミュレータの接続先を返す。なければ起動する。"""
    existing = os.environ.get("FIRESTORE_EMULATOR_HOST")
    if existing:
        yield existing
        return

    gcloud = shutil.which("gcloud")
    if gcloud is None:
        if os.environ.get("CI"):
            pytest.fail("gcloud が見つからない")
        pytest.skip("gcloud が見つからない")

    process = subprocess.Popen(
        [gcloud, "emulators", "firestore", "start", f"--host-port={EMULATOR_HOST}"],
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        _wait_for_emulator(process)
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setenv("FIRESTORE_EMULATOR_HOST", EMULATOR_HOST)
            yield EMULATOR_HOST
    finally:
        _stop(process)


@pytest.fixture
def firestore_client(firestore_emulator: str) -> Iterator[firestore.Client]:
    """エミュレータにつながるクライアント。テストの後に全データを消す。"""
    client = firestore.Client(project=PROJECT_ID)
    try:
        yield client
    finally:
        url = (
            f"http://{firestore_emulator}/emulator/v1/projects/{PROJECT_ID}"
            "/databases/(default)/documents"
        )
        request = urllib.request.Request(url, method="DELETE")
        with urllib.request.urlopen(request, timeout=10):
            pass
