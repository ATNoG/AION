"""Pytest configuration and fixtures."""
import sys
from unittest.mock import MagicMock
import os
os.environ.setdefault("DEV_MODE", "true")

# Mock policy_client so tests never make real network calls
class _AllowedResult:
    allowed = True
    reason = None

    def __init__(self, data):
        self.data = data

class MockPolicyClient:
    def __init__(self, *args, **kwargs):
        pass

    async def register_component(self, *args, **kwargs):
        pass

    async def start_heartbeat(self):
        pass

    async def stop_heartbeat(self):
        pass

    async def process_data(self, *args, data=None, **kwargs):
        return _AllowedResult(data)

mock_policy_module = MagicMock()
mock_policy_module.PolicyClient = MockPolicyClient
sys.modules['policy_client'] = mock_policy_module
