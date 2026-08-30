import re

from remote_env_server.app import DASHBOARD_HTML


def test_dashboard_has_structured_renderer_for_all_standard_data_types():
    script = re.findall(r"<script(?:\\s[^>]*)?>(.*?)</script>", DASHBOARD_HTML, re.S)[-1]
    for data_type in ("wifi", "bluetooth", "cell", "gps", "gnss", "sensor", "environment", "other"):
        assert f"render{data_type.title()}Data" in script
    assert "<pre class=\\\"data-json\\\">" not in script
    assert "data_type_normalized" in script
    assert "renderStructuredData" in script
