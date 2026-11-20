from base import report


def test_reports_carry_a_name_cloudflare_lets_through():
    """Cloudflare refuses Python's own User-Agent (Python-urllib/3.x, error 1010) before the hub sees the report."""
    h = report.headers({"node": {"token": "t"}})
    assert h["User-Agent"] == "base" and h["Authorization"] == "Bearer t"
