"""Isolated loopback-only entry point used by the Playwright harness."""

import os
import tempfile

from backend.app.api.v1.jobs import fake_enabled
from backend.app.main import app

directory = tempfile.TemporaryDirectory()
os.environ.update(
    HUB_DATA_DIR=directory.name,
    HUB_PORT="18764",
    HUB_AUTH_TOKEN="synthetic-local",
    HUB_ALLOWED_ORIGINS="http://127.0.0.1:18764",
    HUB_HOST="127.0.0.1",
)
app.dependency_overrides[fake_enabled] = lambda: True
