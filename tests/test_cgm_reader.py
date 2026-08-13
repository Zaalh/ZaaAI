import json

import actions.cgm_reader as cgm


def test_configured_urls_are_private_ordered_and_deduplicated(tmp_path, monkeypatch):
    config = tmp_path / "cgm.json"
    config.write_text(
        json.dumps({"base_urls": ["private-host:1337", "shared-host:1337"]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(cgm, "CGM_CONFIG_PATH", config)
    monkeypatch.setattr(cgm, "DEFAULT_CGM_URLS", ("http://shared-host:1337/",))
    monkeypatch.setenv("CGM_BASE_URLS", "env-host:1337, private-host:1337")

    assert cgm._configured_default_urls() == [
        "http://env-host:1337/",
        "http://private-host:1337/",
        "http://shared-host:1337/",
    ]


def test_reader_falls_back_after_reachable_server_has_no_cgm_data(monkeypatch):
    first = "http://first:1337/"
    second = "http://second:1337/"
    monkeypatch.setattr(cgm, "_resolved_default_url", None)
    monkeypatch.setattr(cgm, "_configured_default_urls", lambda: [first, second])
    monkeypatch.setattr(cgm, "_port_is_open", lambda url, timeout: True)

    def fake_fetch_json(session, url, timeout):
        if url.startswith(first):
            return {"status": "ok"}
        return [{"sgv": 108, "direction": "Flat"}]

    monkeypatch.setattr(cgm, "_fetch_json", fake_fetch_json)
    monkeypatch.setattr(cgm, "_fetch_text", lambda session, url, timeout: "")

    result = cgm.cgm_reader({"action": "current"})

    assert "6.0 mmol/L" in result
    assert second in result
    assert cgm._resolved_default_url == second


def test_explicit_url_does_not_try_configured_defaults(monkeypatch):
    monkeypatch.setattr(
        cgm,
        "_configured_default_urls",
        lambda: (_ for _ in ()).throw(AssertionError("defaults should not be read")),
    )
    monkeypatch.setattr(cgm, "_port_is_open", lambda url, timeout: False)

    result = cgm.cgm_reader({"url": "explicit-host:1337"})

    assert "http://explicit-host:1337/" in result
