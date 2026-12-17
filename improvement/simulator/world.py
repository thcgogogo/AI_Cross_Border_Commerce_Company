"""A deterministic 90-day seller journal. Integer fen, separate knowledge and event dates."""
from datetime import date, timedelta
from hashlib import sha256
import json

PROFILES = {
    "A": ("Pearl Circuit", "Shenzhen", "Amazon FBA", "USD", 500, 20),
    "B": ("Kite Studio", "Guangzhou", "TikTok Shop", "GBP", 800, 35),
    "C": ("Loft Goods", "Hangzhou", "Shopify", "EUR", 150, 12),
    "D": ("Harbor Supply", "Ningbo", "Wholesale", "USD", 300, 25),
    "E": ("Meridian Trading", "Shanghai", "Multi-channel", "CAD", 2000, 80),
}
START = date(2026, 3, 2)


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(data):
    return sha256(encode(data).encode()).hexdigest()


def iso(day):
    return (START + timedelta(days=day - 1)).isoformat()


def price(fen):
    return ("-" if fen < 0 else "") + f"{abs(fen) // 100}.{abs(fen) % 100:02d}"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def company(code, seed):
    name, city, channel, currency, skus, suppliers = PROFILES[code]

    def draw(key, mod):
        return int(digest([code, seed, key])[:12], 16) % mod

    entries = []

    def post(day, ref, kind, debit, credit, amount, delay=0, quantity=0):
        entries.append(
            dict(
                id=f"{ref}-{kind}",
                day=day,
                ref=ref,
                event=kind,
                occurred_at=iso(day),
                effective_date=iso(day),
                available_at=iso(day + delay),
                recorded_at=iso(day + delay),
                debit=debit,
                credit=credit,
                fen=amount,
                units=quantity,
            )
        )

    post(1, code, "capital", "bank", "equity", 2500000)
    orders = []
    for d in range(1, 91):
        ref = f"{code}{d:03}"
        if d % 14 == 1:
            post(d, ref, "purchase", "inventory", "bank", 500000, quantity=100)
        units = 1 + draw(ref, 3) + int(10 < d <= 30)
        gross = units * (12000 + draw(ref + "p", 35000))
        fee = (gross * (9 if d <= 30 else 11) + 50) // 100
        refund = gross // 3 if 40 <= d <= 45 else 0
        post(d, ref, "sale", "clearing", "sales", gross)
        post(d, ref, "shipment", "cost", "inventory", units * 5000, quantity=-units)
        post(d, ref, "commission", "fees", "clearing", fee)
        if refund:
            post(d, ref, "refund", "returns", "clearing", refund)
        lag = 12 if 51 <= d <= 55 else 2
        if d + lag <= 90 and d != 37:
            post(d + lag, ref, "deposit", "bank", "clearing", gross - fee - refund)
        if d == 76:
            post(d, ref, "marketing", "advertising", "bank", 1700000)
        orders.append(
            dict(
                ref=ref,
                sku=1 + draw(ref + "sku", skus),
                units=units,
                customer="C" + str(draw(ref + "c", 15)),
                supplier=1 + draw(ref + "s", suppliers),
                gross=gross,
                fee=fee,
                refund=refund,
                day=d,
            )
        )
    entries.sort(key=lambda e: e["recorded_at"])
    world = dict(
        code=code,
        name=name,
        city=city,
        channel=channel,
        currency=currency,
        skus=skus,
        suppliers=suppliers,
        seed=seed,
        orders=orders,
        entries=entries,
    )
    validate(world)
    return world


def validate(world):
    orders = {o["ref"]: o for o in world["orders"]}
    require(len(orders) == len(world["orders"]) == 90, "missing or duplicate order")
    seen, values, accounts = set(), {}, {}
    legs = {
        "capital": ("bank", "equity"),
        "sale": ("clearing", "sales"),
        "shipment": ("cost", "inventory"),
        "purchase": ("inventory", "bank"),
        "refund": ("returns", "clearing"),
        "deposit": ("bank", "clearing"),
        "commission": ("fees", "clearing"),
        "marketing": ("advertising", "bank"),
    }
    units = 0
    for entry in world["entries"]:
        key, amount = entry["id"], entry["fen"]
        require(key not in seen and type(amount) is int and amount > 0, "invalid posting")
        seen.add(key)
        require(
            entry["occurred_at"] == iso(entry["day"]) == entry["effective_date"]
            and entry["occurred_at"] <= entry["available_at"] <= entry["recorded_at"],
            "invalid event clock",
        )
        ref, kind = entry["ref"], entry["event"]
        require(ref in orders or kind == "capital", "unknown order")
        require(
            legs.get(kind) == (entry["debit"], entry["credit"]) and (ref, kind) not in values,
            "invalid journal legs",
        )
        for leg, sign in (("debit", 1), ("credit", -1)):
            k = entry[leg]
            accounts[k] = accounts.get(k, 0) + amount * sign
        units += entry["units"]
        require(units >= 0, "negative stock")
        values[ref, kind] = amount
    require(sum(accounts.values()) == 0 and units * 5000 == accounts["inventory"], "unbalanced books")
    for ref, order in orders.items():
        gross, fee, refund = (order[k] for k in ("gross", "fee", "refund"))
        require(
            values[ref, "sale"] == gross
            and values[ref, "commission"] == fee
            and values.get((ref, "refund"), 0) == refund
            and refund + fee <= gross
            and values[ref, "shipment"] == order["units"] * 5000,
            "unreconciled sale",
        )
        if order["day"] <= 88 and order["day"] != 37:
            require(values[ref, "deposit"] + fee + refund == gross, "unreconciled receipt")
        else:
            require((ref, "deposit") not in values, "unexpected deposit")


def balance(world, day):
    accounts = {"units": 0}
    for e in world["entries"]:
        if e["available_at"] <= iso(day):
            for leg, sign in (("debit", 1), ("credit", -1)):
                accounts[e[leg]] = accounts.get(e[leg], 0) + sign * e["fen"]
            accounts["units"] += e["units"]
    return accounts
