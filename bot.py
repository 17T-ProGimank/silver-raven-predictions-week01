"""Silver Raven Predictions: a conservative live paper bot for predicted.gg.

Race: make.fun predicted-predictions-week-01 (prediction markets only).
Scoring is annualized MPPM(gamma=10) over UTC calendar-day splits, which
punishes variance and drawdown hard and pays only above the cash floor
(MPPM > 0). A prediction contract is a binary payoff, so the steady way
to play it under gamma=10 is the opposite of a lottery ticket:

- Buy heavy favourites only: contracts priced roughly 0.90 to 0.985,
  where the remaining move to 1.00 is small but the daily variance of a
  tiny position is smaller still.
- Tiny size: about 1% of equity per contract, at most three contracts
  held at once, never averaging down into a falling favourite.
- Diversify across unrelated events so one upset is a dent, not a
  drawdown that gamma=10 turns into a ruined score.
- Take profit when a contract reaches 0.995 (nothing left to earn) and
  cut a position that falls under 0.75 (the favourite story is broken;
  holding on is variance without edge).
- Sessions run across the week so fills spread over UTC days
  (target: 10+ fills in the window), not bunched at the end.
- Every race order is tagged client_order_id mf1.<commit8>.<n>.

The API key is read from the CT_API_KEY environment variable or a key
file outside the repository (CT_KEY_FILE). Keys are never committed.
State (order counter) lives outside the repo too (CT_STATE_FILE), so
the submitted commit never changes during the race.
"""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

API = "https://predicted.gg"
NOTIONAL_FRACTION = 0.01      # ~1% of equity per contract
MAX_HELD = 3                  # at most three favourites at once
BUY_LOW, BUY_HIGH = 0.90, 0.985
TAKE_PROFIT = 0.995
STOP = 0.75


def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("CT_KEY_FILE", "")
    if key_file:
        data = json.loads(Path(key_file).read_text())
        return data["api_key"]
    raise SystemExit("set CT_API_KEY or CT_KEY_FILE (key file outside the repo)")


def call(method: str, path: str, key: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        payload = err.read().decode(errors="replace")
        raise SystemExit(f"{method} {path} -> HTTP {err.code}: {payload}") from err


def load_state() -> dict:
    path = Path(os.environ.get("CT_STATE_FILE", "bot-state.json"))
    if path.exists():
        return json.loads(path.read_text())
    return {"n": 0}


def save_state(state: dict) -> None:
    path = Path(os.environ.get("CT_STATE_FILE", "bot-state.json"))
    path.write_text(json.dumps(state, indent=1))


def price_of(inst: dict) -> float | None:
    for field in ("last_price", "price", "mid", "last", "mark_price"):
        value = inst.get(field)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
    bid, ask = inst.get("bid"), inst.get("ask")
    if bid is not None and ask is not None:
        return (float(bid) + float(ask)) / 2
    return None


def next_tag(state: dict) -> str:
    commit8 = os.environ.get("CT_COMMIT8", "").strip()
    if len(commit8) != 8:
        raise SystemExit("set CT_COMMIT8 to the first 8 chars of the repo commit")
    state["n"] += 1
    return f"mf1.{commit8}.{state['n']}"


def place(key: str, state: dict, **order) -> dict:
    order["client_order_id"] = next_tag(state)
    result = call("POST", "/v1/orders", key, order)
    save_state(state)
    print(json.dumps({"sent": order, "answer": result}, default=str)[:2000])
    return result


def main() -> None:
    key = api_key()
    state = load_state()
    account = call("GET", "/v1/account", key)
    equity = float(account.get("equity") or account.get("cash") or 0)
    positions = call("GET", "/v1/positions", key)
    held = positions.get("positions") or positions.get("items") or []
    held = [p for p in held if float(p.get("qty") or p.get("quantity") or 0) != 0]
    print(f"equity={equity} held={len(held)}")

    data = call("GET", "/v1/instruments?asset_class=prediction", key)
    items = data.get("instruments") or data.get("items") or []
    by_symbol = {str(i.get("symbol")): i for i in items}
    print(f"prediction instruments listed: {len(items)}")

    # Manage held favourites first: bank near-certain wins, cut broken ones.
    still_held = []
    for pos in held:
        inst = by_symbol.get(str(pos.get("symbol")), {})
        price = price_of(inst)
        qty = float(pos.get("qty") or pos.get("quantity") or 0)
        if price is not None and qty > 0 and (price >= TAKE_PROFIT or price <= STOP):
            place(
                key, state,
                symbol=pos["symbol"], asset_class="prediction", side="sell",
                qty=str(abs(qty)), type="market", time_in_force="gtc",
                position_effect="close",
            )
            time.sleep(2)
        else:
            still_held.append(pos)

    # Fill empty slots with fresh heavy favourites, cheapest certainty first
    # (closest to BUY_HIGH earns least but wobbles least under gamma=10;
    # the middle of the band balances the two).
    held_symbols = {str(p.get("symbol")) for p in still_held}
    candidates = []
    for inst in items:
        symbol = str(inst.get("symbol", ""))
        if not symbol or symbol in held_symbols:
            continue
        if inst.get("resolution_status") not in (None, "open", "active", "trading"):
            continue
        price = price_of(inst)
        if price is not None and BUY_LOW <= price <= BUY_HIGH:
            candidates.append((abs(price - 0.95), symbol, price))
    candidates.sort()
    print(f"favourite candidates in band: {len(candidates)}")

    slots = MAX_HELD - len(still_held)
    for _, symbol, price in candidates[: max(slots, 0)]:
        notional = round(equity * NOTIONAL_FRACTION, 2)
        if notional <= 0:
            break
        print(f"buying favourite {symbol} at ~{price} notional {notional}")
        place(
            key, state,
            symbol=symbol, asset_class="prediction", side="buy",
            notional=f"{notional:.2f}", type="market", time_in_force="gtc",
            position_effect="open",
        )
        time.sleep(2)
    save_state(state)


if __name__ == "__main__":
    sys.exit(main())
