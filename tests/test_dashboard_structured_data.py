import re

from remote_env_server.app import DASHBOARD_HTML


def test_dashboard_has_structured_renderer_for_all_standard_data_types():
    script = re.findall(r"<script(?:\\s[^>]*)?>(.*?)</script>", DASHBOARD_HTML, re.S)[-1]
    for data_type in ("wifi", "bluetooth", "cell", "gps", "gnss", "sensor", "environment", "other"):
        assert f"render{data_type.title()}Data" in script
    assert "<pre class=\\\"data-json\\\">" not in script
    assert "data_type_normalized" in script
    assert "renderStructuredData" in script
    assert "data-table-scroll" in script
    assert 'class="data-table"' in script
    assert "data-type-card" in script
    assert "data-type-summary" in script
    assert "dataRaw" in script
    assert "扩展字段原始 JSON" in script
    assert "环境数据原始 JSON" in script
    assert "overflow-wrap:anywhere" in DASHBOARD_HTML
    assert "word-break:break-word" in DASHBOARD_HTML
    assert "已连接" in script
    assert "网关" in script
    assert "DNS 服务器" in script
    assert "IP 地址" in script
    assert "蓝牙已开启" in script
    assert "已配对" in script
    assert "已注册" in script
