"""The UI's pages, one router per area (#76). ``ROUTERS`` is the order ``app._create_app`` includes them in."""

from __future__ import annotations

from . import (
               broker_login,
               brokers,
               check,
               lookthrough,
               overview,
               security,
               services,
               settings,
               setup,
)

ROUTERS = [setup.router, services.router, overview.router, settings.router, brokers.router, broker_login.router,
           check.router,
           lookthrough.router,
           security.router]
