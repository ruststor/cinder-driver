import unittest
from unittest import mock

import sys

# Mocking OpenStack dependencies
mock_oslo_config = mock.MagicMock()
mock_cinder = mock.MagicMock()
mock_cinder_i18n = mock.MagicMock()
mock_cinder_i18n._.side_effect = lambda x: x

class MockCinderException(Exception):
    def __init__(self, message=None, **kwargs):
        super().__init__(message or kwargs.get('data') or "")

mock_cinder.exception = mock.MagicMock()
mock_cinder.exception.VolumeBackendAPIException = MockCinderException
mock_cinder.exception.VolumeDriverException = MockCinderException
mock_cinder.exception.VolumeIsBusy = MockCinderException

sys.modules['oslo_config'] = mock_oslo_config
sys.modules['cinder'] = mock_cinder
sys.modules['cinder.exception'] = mock_cinder.exception
sys.modules['cinder.i18n'] = mock_cinder_i18n
sys.modules['cinder.volume'] = mock_cinder
sys.modules['cinder.volume.driver'] = mock_cinder
sys.modules['cinder.volume.volume_utils'] = mock_cinder
mock_cinder.driver = mock_cinder
mock_cinder.volume_utils = mock_cinder

class MockVolumeDriver(object):
    def __init__(self, *args, **kwargs):
        self.configuration = mock.MagicMock()

mock_cinder.VolumeDriver = MockVolumeDriver

# Mock requests module with proper Exception base classes to avoid TypeErrors
class MockConnectionError(Exception):
    pass

class MockTimeout(Exception):
    pass

class MockHTTPError(Exception):
    pass

class MockRequestException(Exception):
    pass

mock_requests = mock.MagicMock()
mock_requests.exceptions.ConnectionError = MockConnectionError
mock_requests.exceptions.Timeout = MockTimeout
mock_requests.exceptions.HTTPError = MockHTTPError
mock_requests.exceptions.RequestException = MockRequestException
mock_requests.Session.return_value = mock_requests
sys.modules['requests'] = mock_requests

from ruststor import driver
