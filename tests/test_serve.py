"""``web.serve.serve``: which servers it starts, with which settings."""

import asyncio
import logging

import pytest

from brokersync.web import serve as serve_mod


@pytest.fixture
def started(monkeypatch):
    servers = []

    class FakeServer:
        def __init__(self, config):
            self.config, self.should_exit = config, False
            servers.append(self)

        async def serve(self):
            self.should_exit = True

    monkeypatch.setattr(serve_mod.uvicorn, "Server", FakeServer)
    monkeypatch.delenv("COMPANION_TRUST_PROXY", raising=False)
    return servers


def test_with_a_certificate_the_ui_is_https_and_the_second_port_only_redirects(tmp_path, started):
    serve_mod.serve(tmp_path, host="127.0.0.1", port=8443, certfile="c.pem", keyfile="k.pem", redirect_port=8090)
    ui, redirect = (s.config for s in started)
    assert (ui.port, ui.ssl_certfile, ui.ssl_keyfile) == (8443, "c.pem", "k.pem")
    assert (redirect.port, redirect.ssl_certfile) == (8090, None)
    for config in (ui, redirect):
        assert not config.access_log and not config.server_header
    assert ui.proxy_headers is False


def test_without_tls_there_is_one_server_and_a_warning(tmp_path, started, caplog, monkeypatch):
    monkeypatch.setenv("COMPANION_TRUST_PROXY", "192.168.1.2")
    with caplog.at_level(logging.WARNING, logger=serve_mod.__name__):
        serve_mod.serve(tmp_path, host="127.0.0.1", port=8090, certfile=None, keyfile=None, redirect_port=8091)
    [ui] = (s.config for s in started)
    assert ui.proxy_headers is True and ui.forwarded_allow_ips == "192.168.1.2"
    assert "without TLS" in caplog.text


def test_the_redirect_answers_the_lifespan_messages():
    messages = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])
    sent = []

    async def receive():
        return next(messages)

    async def send(message):
        sent.append(message["type"])

    asyncio.run(serve_mod.redirect_app(8443)({"type": "lifespan"}, receive, send))
    assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
