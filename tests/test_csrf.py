import logging

from kube_power.config import Settings
from webapp import client


def test_cross_site_requests_refused(caplog):
    c = client(Settings())
    refused = [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},  # another subdomain
        {"Origin": "https://evil.example.com"},
        {"Origin": "null"},
        {"Origin": "http://testserver", "X-Forwarded-Host": "kube-power.example.com"},
    ]
    with caplog.at_level(logging.WARNING):
        for headers in refused:
            r = c.post("/api/clusters/k3s/apps/immich/stop", headers=headers)
            assert r.status_code == 403 and r.json() == {"detail": "cross-site request refused"}, headers
    assert "cross-site POST /api/clusters/k3s/apps/immich/stop refused" in caplog.text
    allowed = [
        {},  # curl, scripts
        {"Sec-Fetch-Site": "same-origin"},  # the UI
        {"Sec-Fetch-Site": "none"},
        {"Origin": "http://testserver"},
        {"Origin": "https://kube-power.example.com", "X-Forwarded-Host": "kube-power.example.com, proxy"},
    ]
    for headers in allowed:
        assert c.post("/api/clusters/k3s/apps/immich/stop", headers=headers).status_code == 202, headers
    assert c.get("/api/apps", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200  # reading stays open
