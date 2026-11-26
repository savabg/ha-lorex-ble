"""Fixtures for Lorex BLE integration tests."""
import pytest

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable(enable_custom_integrations, mock_bluetooth):
    """Load custom_components/ and mock out the Bluetooth adapters."""
    yield
