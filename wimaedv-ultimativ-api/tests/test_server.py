import pytest

from app.config import Settings
from app.server import validate_network_exposure


def test_lan_bind_requires_api_key():
    with pytest.raises(RuntimeError):
        validate_network_exposure(Settings(bind_host="0.0.0.0", api_key=""))
    validate_network_exposure(Settings(bind_host="0.0.0.0", api_key="secret"))
    validate_network_exposure(Settings(bind_host="127.0.0.1", api_key=""))
