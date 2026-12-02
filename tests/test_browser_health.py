from datetime import datetime, timedelta, timezone

import pytest

from test_bootstrap import implementation


def test_live_browser_requires_project_platform_permission():
    capabilities = implementation("collection.capability")
    now = datetime.now(timezone.utc)
    valid = capabilities.BrowserPermission("case", "test-account", "official-approval-reference",
                                           now - timedelta(minutes=1), now + timedelta(hours=1), 10, 4)
    assert capabilities.check_browser_permission("browser_live", "case", valid, now, planned_slots=10) == "consumer_web"
    for permission in (None, valid):
        with pytest.raises(PermissionError):
            capabilities.check_browser_permission("browser_live", "different", permission, now, planned_slots=10)
    with pytest.raises(PermissionError):
        capabilities.check_browser_permission("browser_live", "case", valid, now + timedelta(hours=2), planned_slots=10)
    with pytest.raises(PermissionError):
        capabilities.check_browser_permission("browser_live", "case", valid, now, planned_slots=11)
    assert capabilities.check_browser_permission("fixture", "case", None, now, planned_slots=10) == "fixture"
