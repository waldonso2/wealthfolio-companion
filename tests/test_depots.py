"""Several Scalable depots under one login: own accounts and state, one session."""

import re

from brokersync import config as config_mod
from brokersync.adapters import ADAPTERS
from brokersync.adapters import scalable as sc_mod
from brokersync.adapters.scalable import ScalableAdapter
from brokersync.sync import Syncer
from brokersync.vault import Vault
from brokersync.wealthfolio import WealthfolioClient
from brokersync.web.app import create_app

from .fakes import PASSWORD, FakeWealthfolio
from .helpers import first_password
from .test_sync import RecordingNotifier

ADDED = ["scalable", "scalable-2"]


def setup(tmp_path, wf, *, safe=False):
    cfg = config_mod.Config(wealthfolio_url="http://wf.local:8080", sync_mode="safe" if safe else "auto")
    cfg.brokers["scalable"] = config_mod.BrokerConfig(enabled=True, cash_account_id="acc-cash",
                                                      portfolio_account_id="acc-depot")
    config_mod.save(tmp_path, cfg)
    vault = Vault(tmp_path)
    vault.update(lambda d: d.update(wealthfolio_password=PASSWORD, wealthfolio_checked=True))
    vault.set_broker_credentials("scalable", {"portfolio_id": "one"})
    return vault


def syncer(tmp_path, wf, notifier):
    s = Syncer(tmp_path, wealthfolio=lambda u, p: WealthfolioClient(u, p, transport=wf.transport()),
               notifier=notifier, adapters={k: ADAPTERS[k] for k in ADDED})
    s.recalc_wait = 0
    return s


def add_second(tmp_path, vault):
    config_mod.update(tmp_path, lambda c: c.brokers.__setitem__("scalable-2", config_mod.BrokerConfig(
        enabled=True, cash_account_id="acc-cash-2", portfolio_account_id="acc-depot-2")))
    vault.set_broker_credentials("scalable-2", {"portfolio_id": "two"})


def test_the_second_depot_uses_the_first_ones_session(tmp_path, monkeypatch):
    used = []

    class Recording(sc_mod._Replay):
        def run(self, *args):
            if "--portfolio-id" in args:
                used.append(args[args.index("--portfolio-id") + 1])
            return {"items": [], "cursor": None, "cash_balance": "0"}

    def factory(files):
        assert files == {"session.json": "{}"}
        return Recording({})

    monkeypatch.setattr(ScalableAdapter, "cli_factory", factory)
    wf = FakeWealthfolio()
    vault = setup(tmp_path, wf)
    add_second(tmp_path, vault)
    vault.set_broker_session("scalable", {"files": {"session.json": "{}"}})
    results = syncer(tmp_path, wf, RecordingNotifier()).run()
    assert [(r.broker, r.status) for r in results] == [("scalable", "ok"), ("scalable-2", "ok")]
    assert sorted(set(used)) == ["one", "two"]
    assert "session" not in vault.broker("scalable-2") or not vault.broker("scalable-2")["session"]


def test_a_login_needed_is_asked_once(tmp_path, monkeypatch):
    from brokersync.adapters import AuthRequired, Challenge

    calls = []

    def login(self):
        calls.append(self.key)
        raise AuthRequired(Challenge("confirm", "neu anmelden"))

    monkeypatch.setattr(ScalableAdapter, "login", login)
    monkeypatch.setattr(ScalableAdapter, "close", lambda self: None)
    wf = FakeWealthfolio()
    vault = setup(tmp_path, wf)
    add_second(tmp_path, vault)
    notifier = RecordingNotifier()
    results = syncer(tmp_path, wf, notifier).run()
    assert calls == ["scalable"] and [r.status for r in results] == ["needs_auth", "skipped"]
    assert len([n for n in notifier.sent if "Anmeldung" in n[0]]) == 1


def test_the_page_adds_a_depot_and_refuses_shared_ids_and_accounts(tmp_path):
    from fastapi.testclient import TestClient

    wf = FakeWealthfolio()
    vault = setup(tmp_path, wf)
    app = create_app(tmp_path, wealthfolio=lambda u, p: WealthfolioClient(u, p, transport=wf.transport()),
                     notifier=RecordingNotifier())
    client = TestClient(app, base_url="http://sync.local:8090")
    first_password(client)
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/broker").text).group(1)
    assert 'href="/brokers/scalable-2"' in client.get("/brokers/scalable").text
    assert "Depot 2" not in client.get("/brokers").text
    form = {"csrf": token, "cred_portfolio_id": "one", "cash_account_id": "acc-cash",
            "portfolio_account_id": "acc-depot-2"}
    r = client.post("/brokers/scalable-2", data=form)
    assert r.status_code == 422 and "schon bei einem anderen Depot" in r.text and "gehört schon" in r.text
    r = client.post("/brokers/scalable-2", data=form | {"cred_portfolio_id": "two", "cash_account_id": "acc-cash-2"})
    assert r.status_code == 200 and vault.broker("scalable-2")["credentials"] == {"portfolio_id": "two"}
    assert "Depot 2" in client.get("/brokers").text
    r = client.post("/brokers/scalable", data=form | {"cred_portfolio_id": "", "portfolio_account_id": "acc-depot"})
    assert r.status_code == 422 and "braucht jedes seine Depot-ID" in r.text
    r = client.post("/brokers/scalable/remove", data={"csrf": token, "name": "Scalable Capital"})
    assert "Entferne zuerst die weiteren Depots" in r.text and "scalable" in config_mod.load(tmp_path).brokers
    client.post("/brokers/scalable-2/remove", data={"csrf": token, "name": "Scalable Capital (Depot 2)"})
    assert "scalable-2" not in config_mod.load(tmp_path).brokers and not vault.broker("scalable-2")
