import pytest


@pytest.fixture(autouse=True, scope="session")
def mock_bluetooth_adapters():
    """Bluetooth is not used here, and the kit's own patch needs an exact habluetooth version."""
