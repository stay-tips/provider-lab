import pytest
from fastapi.testclient import TestClient

from provider_lab.management.app import create_management_app
from provider_lab.provider_gateway.app import create_provider_app
from provider_lab.runtime import Runtime


@pytest.fixture
def clients():
    runtime = Runtime()
    with (
        TestClient(create_provider_app(runtime)) as provider,
        TestClient(create_management_app(runtime)) as management,
    ):
        yield provider, management
