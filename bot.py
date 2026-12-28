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
  (target: 10+ fills in the window), not bunched at the end. When all
  three slots are held and nothing hits take-profit or stop, the oldest
  favourite is rotated out for a fresh one, so fills keep landing each
  session instead of the book sitting idle below the fill minimum.
- Markets resolving after the race ends are preferred, so no position
  takes a binary resolution jump inside the scored window.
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


def favourite_candidates(key: str) -> list[tuple]:
    """Heavy favourites from the public prediction asset list.

    Instruments carry no price and predicted.gg serves no quote endpoint;
    each bot brings its own market data. Here that is the public asset
    list plus each market's own page: its price is the Yes outcome, so a
    Yes price near 0.05 makes the No contract the 0.95 favourite.
    Returns (long_dated_first, distance_from_0.95, symbol, price) rows.
    """
    data = call("GET", "/v1/assets?class=prediction&limit=50", key)
    rows = []
    for asset in data.get("items") or []:
        slug = asset.get("slug")
        symbols = asset.get("symbols") or []
        if not slug or not symbols:
            continue
        try:
            market = call("GET", f"/v1/assets/prediction/{slug}/market", key)
            yes_price = float(market["price"])
        except (SystemExit, KeyError, TypeError, ValueError):
            continue
        if BUY_LOW <= yes_price <= BUY_HIGH:
            side, price = "_YES.", yes_price
        elif BUY_LOW <= 1 - yes_price <= BUY_HIGH:
            side, price = "_NO.", 1 - yes_price
        else:
            continue
        symbol = next((s for s in symbols if side in s), None)
        if not symbol:
            continue
        # Prefer markets resolving after the race window (2027-01-03):
        # no binary resolution jump inside the scored days.
        long_dated = 0 if str(market.get("ends_at", "")) > "2027-01-03" else 1
        rows.append((long_dated, abs(price - 0.95), symbol, price))
    rows.sort()
    return rows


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

    # Manage held favourites first: bank near-certain wins, cut broken
    # ones. The position's own mark_price is the closing touch.
    still_held = []
    sold = set()
    for pos in held:
        qty = float(pos.get("qty") or pos.get("quantity") or 0)
        mark = pos.get("mark_price")
        price = float(mark) if mark is not None else None
        if price is not None and qty > 0 and (price >= TAKE_PROFIT or price <= STOP):
            place(
                key, state,
                symbol=pos["symbol"], asset_class="prediction", side="sell",
                qty=str(abs(qty)), type="market", time_in_force="gtc",
                position_effect="close",
            )
            sold.add(str(pos["symbol"]))
            time.sleep(2)
        else:
            still_held.append(pos)

    # Rotate the oldest favourite out when the book is full, so fills
    # keep landing across UTC days toward the 10-fill minimum.
    if len(still_held) >= MAX_HELD:
        oldest = min(still_held, key=lambda p: str(p.get("opened_at", "")))
        qty = float(oldest.get("qty") or 0)
        if qty > 0:
            print(f"rotating out oldest favourite {oldest['symbol']}")
            place(
                key, state,
                symbol=oldest["symbol"], asset_class="prediction", side="sell",
                qty=str(abs(qty)), type="market", time_in_force="gtc",
                position_effect="close",
            )
            sold.add(str(oldest["symbol"]))
            still_held.remove(oldest)
            time.sleep(2)

    # Fill empty slots with fresh heavy favourites: long-dated first,
    # then closest to 0.95 (the middle of the band balances return
    # against the wobble gamma=10 punishes).
    held_symbols = {str(p.get("symbol")) for p in still_held} | sold
    candidates = [c for c in favourite_candidates(key) if c[2] not in held_symbols]
    print(f"favourite candidates in band: {len(candidates)}")

    slots = MAX_HELD - len(still_held)
    for _, _, symbol, price in candidates[: max(slots, 0)]:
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
