"""Compares what the broker says with what Wealthfolio has - like the addon's
pre-import check (``reconcile.ts``), but against the live accounts.

- **Cash:** the broker's balance per currency vs. Wealthfolio's cash holding on
  the cash account.
- **Cash on the securities account:** always 0 - every payment there is
  funded from / swept to the cash account (``brokersync.mapping``).
- **Positions** (brokers that report them): shares per ISIN vs. Wealthfolio's
  holdings on the securities account, matched by the asset the ISIN is booked
  under (learned from its trades, ``brokersync.assets``), else by symbol.
- **A "$CASH" position** on either account: a transfer booked as a securities
  transfer of a cash placeholder, which moved no money.

Wealthfolio recalculates holdings in the background after new activities, so
a single deviation right after a sync may be a recalculation in progress; the
sync only reports deviations that show up in two runs in a row.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation

from .mapping import is_cash_symbol
from .model import SAVINGS, CashBalance, Position

CASH_TOLERANCE = Decimal("0.01")
SHARES_TOLERANCE = Decimal("0.0001")


@dataclass(frozen=True)
class Deviation:
    kind: str  # "cash" | "position"
    key: str  # currency or ISIN
    name: str
    broker: str
    wealthfolio: str

    def as_dict(self) -> dict:
        return asdict(self)


def _dec(v) -> Decimal:
    try:
        return Decimal(str(v)) if v is not None else Decimal(0)
    except InvalidOperation:
        return Decimal(0)


def _fmt(d: Decimal) -> str:
    s = format(d.normalize(), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _cash(holdings: list[dict]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for h in holdings:
        if (h.get("holdingType") or "").lower() == "cash":
            ccy = h.get("localCurrency") or (h.get("instrument") or {}).get("currency") or ""
            out[ccy] = out.get(ccy, Decimal(0)) + _dec(h.get("quantity"))
    return out


def _is_security(h: dict) -> bool:
    return (h.get("holdingType") or "").lower() == "security" and not h.get("isClosed")


def compare(cash: list[CashBalance], positions: list[Position] | None, wf_cash: list[dict],
            wf_portfolio: list[dict], symbol_of: dict[str, str],
            asset_of: dict[str, str] | None = None, *, wf_savings: list[dict] | None = None,
            savings_label: str = "") -> list[Deviation]:
    """Deviations between broker and Wealthfolio.

    A position is found by its asset (``asset_of``: ISIN → Wealthfolio asset id,
    see ``brokersync.assets``), else by the symbol it is booked under
    (``symbol_of``: ISIN → mapped symbol, else the ISIN).
    """
    out = _cash_deviations(cash, wf_cash, wf_savings, savings_label)
    out += _stray_cash(wf_cash, wf_portfolio)
    if positions is not None:
        out += _position_deviations(positions, wf_portfolio, symbol_of, asset_of or {})
    return out


def _cash_deviations(cash: list[CashBalance], wf_cash: list[dict], wf_savings: list[dict] | None,
                     savings_label: str) -> list[Deviation]:
    out: list[Deviation] = []
    wf_cash_by_ccy = _cash(wf_cash)
    wf_savings_by_ccy = _cash(wf_savings or [])
    for c in cash:
        if c.account == SAVINGS:
            # The savings account's balance (Tagesgeld) against its own Wealthfolio account.
            if wf_savings is None:
                continue
            have = wf_savings_by_ccy.get(c.currency, Decimal(0))
            if abs(have - c.amount) > CASH_TOLERANCE:
                out.append(Deviation("cash", f"savings:{c.currency}", f"{savings_label or 'Sparkonto'} {c.currency}",
                                     _fmt(c.amount), _fmt(have)))
            continue
        have = wf_cash_by_ccy.get(c.currency, Decimal(0))
        if abs(have - c.amount) > CASH_TOLERANCE:
            out.append(Deviation("cash", c.currency, f"Cash {c.currency}", _fmt(c.amount), _fmt(have)))
    return out


def _stray_cash(wf_cash: list[dict], wf_portfolio: list[dict]) -> list[Deviation]:
    """Cash on the securities account (must be 0) and ``$CASH`` positions on either account."""
    out: list[Deviation] = []
    for ccy, have in _cash(wf_portfolio).items():
        if abs(have) > CASH_TOLERANCE:
            out.append(Deviation("cash", f"depot:{ccy}", f"Cash {ccy} im Depotkonto", "0", _fmt(have)))
    for where, holdings in (("Cash-Konto", wf_cash), ("Depotkonto", wf_portfolio)):
        for h in holdings:
            inst = h.get("instrument") or {}
            if _is_security(h) and (is_cash_symbol(inst.get("symbol")) or is_cash_symbol(inst.get("id"))) \
                    and abs(_dec(h.get("quantity"))) > SHARES_TOLERANCE:
                symbol = inst.get("symbol") or inst.get("id")
                out.append(Deviation("position", f"{where}:{symbol}", f"Position {symbol} im {where}", "0",
                                     _fmt(_dec(h.get("quantity")))))
    return out


def _position_deviations(positions: list[Position], wf_portfolio: list[dict], symbol_of: dict[str, str],
                         asset_of: dict[str, str]) -> list[Deviation]:
    out: list[Deviation] = []
    # Per asset: (shares, name); found by asset id or by symbol.
    wf_shares: dict[str, tuple[Decimal, str]] = {}
    by_symbol: dict[str, str] = {}
    for h in wf_portfolio:
        inst = h.get("instrument") or {}
        if not _is_security(h) or is_cash_symbol(inst.get("symbol")) or is_cash_symbol(inst.get("id")):
            continue  # $CASH positions are reported by _stray_cash
        symbol = inst.get("symbol") or ""
        key = inst.get("id") or symbol
        qty, _ = wf_shares.get(key, (Decimal(0), ""))
        wf_shares[key] = (qty + _dec(h.get("quantity")), inst.get("name") or symbol)
        by_symbol.setdefault(symbol, key)
    seen: set[str] = set()
    for p in positions:
        key = asset_of.get(p.isin)
        if key not in wf_shares:
            symbol = symbol_of.get(p.isin, p.isin)
            key = by_symbol.get(symbol, symbol)
        seen.add(key)
        have, _ = wf_shares.get(key, (Decimal(0), ""))
        if abs(have - p.shares) > SHARES_TOLERANCE:
            out.append(Deviation("position", p.isin, p.name or key, _fmt(p.shares), _fmt(have)))
    for key, (qty, name) in wf_shares.items():
        if key not in seen and abs(qty) > SHARES_TOLERANCE:
            out.append(Deviation("position", key, name, "0", _fmt(qty)))
    return out
