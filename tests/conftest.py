import sys
from pathlib import Path

import pytest

# Inject permissive safety policy only when explicitly requested
from engine import safety


@pytest.fixture
def permissive_safety(monkeypatch, tmp_path):
    """Explicitly enable permissive safety policy for a test."""
    policy = safety.permissive_test_policy(base_dir=tmp_path)
    monkeypatch.setattr(safety, "_policy", policy)
    # Also patch the dashboard service to use test wrapper for worker launch
    from dashboard.services import DashboardService
    original_start_scan = DashboardService.start_scan
    
    def patched_start_scan(self, fresh=False, confirm_fresh=False):
        from engine.safety import get_policy
        policy = get_policy()
        if not policy.enforce_output_containment:
            # In test mode, use test wrapper for worker launch
            # Save original method and temporarily replace the worker command
            import dashboard.services as services_module
            original_Popen = services_module.subprocess.Popen
            
            def patched_Popen(cmd, **kwargs):
                # Replace main.py with cli_test_wrapper.py in the command
                if cmd and cmd[0].endswith('python') and len(cmd) > 1 and 'main.py' in cmd[1]:
                    wrapper = Path(__file__).resolve().parent / "cli_test_wrapper.py"
                    new_cmd = list(cmd)
                    new_cmd[1] = str(wrapper)
                    cmd = new_cmd
                return original_Popen(cmd, **kwargs)
            
            monkeypatch.setattr(services_module.subprocess, "Popen", patched_Popen)
            try:
                return original_start_scan(self, fresh, confirm_fresh)
            finally:
                monkeypatch.setattr(services_module.subprocess, "Popen", original_Popen)
        return original_start_scan(self, fresh, confirm_fresh)
    
    monkeypatch.setattr(DashboardService, "start_scan", patched_start_scan)
    return policy


@pytest.fixture
def strict_safety(monkeypatch):
    monkeypatch.setattr(safety, "_policy", safety.strict_policy())
    return safety.strict_policy()
