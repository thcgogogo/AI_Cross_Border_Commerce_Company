#!/usr/bin/env python3
"""
load_test.py — how many sellers can work on this server at the same moment?

    python3 scripts/load_test.py https://app.your-domain.com

It signs in as the owner, invites a few test sellers, lets them work at the same time, more and more of
them, and stops when the pages get slow. At the end it deletes the test sellers and their data again.
Run it before real sellers use the site, or at night: the site is slow for everybody meanwhile.

One seller at work does something every 4 to 12 seconds, as somebody who works without a break does. Of
100 clicks about 80 open a page, 5 load the whole site again, 5 send an advertising report of 1,500 lines,
5 a finance check of 1,500 orders and 5 a product photo of 9 megapixels. No AI model is asked, so it
costs nothing; waiting for an AI answer keeps a server far less busy than this.

"Fast enough" means: 95 of 100 answers within 2 seconds (--slow), and hardly any fault.
Needs only Python 3.8 or newer. The password of the owner is asked for and never stored.
"""
import argparse
import getpass
import http.client
import io
import json
import posixpath
import random
import re
import secrets
import ssl
import struct
import sys
import threading
import time
import uuid
import zlib
from collections import Counter, defaultdict
from datetime import date, timedelta
from urllib.parse import urlsplit

NAME = "load-test-{}@example.com"                       # nobody can have an address there
PAUSE = (4, 12)                                         # seconds between two clicks
FILES, CHECK = "the files of the site", "a whole finance check"
APART = {FILES, CHECK}                                  # shown, but no answer to one click
PAGES = {
    "chat": ["/api/chat", "/api/messages"], "today": ["/api/today"], "acquisition": ["/api/acquisition"],
    "ads": ["/api/acquisition", "/api/acquisition/ads", "/api/acquisition/traffic"],
    "creators": ["/api/acquisition/creators", "/api/acquisition/outreach"],
    "studio": ["/api/studio", "/api/acquisition/pictures?platform=amazon"],
    "finance": ["/api/cross-border/settings", "/api/cash/settings", "/api/recon/reports"],
    "reports": ["/api/reports"],
}
PRODUCT = {"platform": "amazon", "product_id": "B0ABCD1234", "name": "Yoga mat", "currency": "USD",
           "price": "25", "product_cost": "6", "shipping_cost": "4", "fee_pct": "15", "keep_profit": "5"}


class Refused(Exception):
    pass


class Seller:
    """One browser."""

    def __init__(self, url, log):
        self.url, self.log, self.cookie, self.link = urlsplit(url), log, "", None

    def _open(self):
        if self.url.scheme == "https":
            return http.client.HTTPSConnection(self.url.netloc, timeout=130,
                                               context=ssl.create_default_context())
        return http.client.HTTPConnection(self.url.netloc, timeout=130)

    def ask(self, kind, method, path, body=None, files=None):
        """Send one request, note how long it took, and return the answer."""
        head, data = {"Cookie": self.cookie} if self.cookie else {}, None
        if files is not None:
            data, head["Content-Type"] = _form(files)
        elif method != "GET":
            data, head["Content-Type"] = json.dumps(body or {}).encode(), "application/json"
        start, status, raw = time.perf_counter(), 0, b""
        for again in (False, True):
            try:
                self.link = self.link or self._open()
                self.link.request(method, path, data, head)
                answer = self.link.getresponse()
                status, raw = answer.status, answer.read()
                for name, value in answer.getheaders():
                    if name.lower() == "set-cookie" and value.startswith("session="):
                        self.cookie = value.split(";")[0]
                break
            except (OSError, http.client.HTTPException) as error:
                # A connection that was idle may have been closed: that is no fault.
                self.link, idle = None, isinstance(error, (http.client.RemoteDisconnected, ConnectionError))
                if again or not idle:
                    break
        self.log(kind, time.perf_counter() - start, status)
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, None


def _form(fields):
    mark, out = uuid.uuid4().hex, io.BytesIO()
    for name, value in fields.items():
        out.write(f'--{mark}\r\nContent-Disposition: form-data; name="{name}"'.encode())
        if isinstance(value, tuple):
            out.write(f'; filename="{value[0]}"\r\n\r\n'.encode() + value[1])
        else:
            out.write(f"\r\n\r\n{value}".encode())
        out.write(b"\r\n")
    out.write(f"--{mark}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={mark}"


def _photo(side=3000):
    """A picture of a blue box on light grey, a little different each time."""
    top = random.randrange(400, 800)
    plain = b"\0" + bytes((238, 238, 236)) * side
    box = plain[:2701] + bytes((30, 80, 170)) * 1200 + plain[-3 * (side - 2100):]
    rows = plain * top + box * 1600 + plain * (side - top - 1600)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


def _report(rows=1500):
    """A search term report with many words, most of them new each time."""
    lines = ["Date,Portfolio name,Currency,Campaign Name,Ad Group Name,Targeting,Match Type,Customer Search Term,"
             "Impressions,Clicks,Spend,7 Day Total Sales,7 Day Total Orders (#),7 Day Total Units (#),Country"]
    last = date.today() - timedelta(days=1)
    for n in range(rows):
        day = last - timedelta(days=n % 28)
        clicks = random.randrange(1, 9)
        lines.append(f"{day:%Y-%m-%d},,USD,C{n % 9},G1,mat,BROAD,mat {random.randrange(4000)},"
                     f"{clicks * 40},{clicks},{clicks * 0.8:.2f},0,0,0,United States")
    return "\n".join(lines).encode()


def _finance(rows=1500):
    orders = [f"O{random.randrange(10 ** 9)}" for _ in range(rows)]
    paid = ["交易时间,交易号,商户订单号,状态,订单金额,结算金额,手续费"]
    paid += [f"2026-06-{n % 28 + 1:02d},T{o},{o},SUCCESS,100.00,99.40,0.60" for n, o in enumerate(orders)]
    ours = ["商户订单号,下单时间,订单金额"] + [f"{o},2026-06-{n % 28 + 1:02d},100.00" for n, o in enumerate(orders)]
    return {"platform_key": "generic", "period": "2026-06",
            "platform_file": ("p.csv", "\n".join(paid).encode()), "ledger_file": ("l.csv", "\n".join(ours).encode()),
            "bank_file": ("b.csv", f"交易日期,收入金额\n2026-07-01,{rows * 99.4:.2f}".encode())}


# ---------------------------------------------------------------------------
# The test sellers
# ---------------------------------------------------------------------------
def _patiently(seller, *asked, what):
    """The site takes only a few sign-ins a minute from one address: wait and try again."""
    while True:
        status, answer = seller.ask("setup", *asked)
        if status != 429:
            break
        time.sleep(13)
    if status >= 400 or status == 0:
        raise Refused(f"{what}: {status} {(answer or {}).get('error', '')}")
    return answer or {}


def join(owner, url, number, log):
    """Invite a test seller and accept the invitation, with a product and first reports."""
    seller, seller.password = Seller(url, log), secrets.token_urlsafe(16)
    link = _patiently(owner, "POST", "/api/owner/invitations", {"email": NAME.format(number)},
                      what="the invitation was refused")["made"]["link"]
    _patiently(seller, "POST", "/api/invite", {"token": link.split("invite=")[1], "name": "Load test",
                                              "password": seller.password}, what="the seller could not join")
    for body in (PRODUCT, {**PRODUCT, "platform": "tiktok", "product_id": "1729384756012345678"}):
        _patiently(seller, "POST", "/api/acquisition/products", body, what="no product could be added")
    _patiently(seller, "POST", "/api/acquisition/ads", None, {"files": ("terms.csv", _report())},
               what="the advertising report was refused")
    return seller


def leave(seller):
    # On a connection of its own, because after Ctrl+C the seller may still be at work.
    last = Seller(seller.url.geturl(), lambda *_: None)
    last.cookie = seller.cookie
    status, answer = last.ask("setup", "POST", "/api/account/delete", {"password": seller.password})
    return status == 200, (answer or {}).get("error", status)


def site_files(seller):
    """What a browser loads before it shows a page: the styles, the planet and every script, by their imports.
    Not the pieces of the Chinese font: which of them a page needs depends on its words."""
    found = ["/", "/fonts.css", "/ui.css", "/style.css", "/assets/fonts/sora.woff2", "/planet/data.js", "/planet/three.min.js",
             "/planet/globe.js"]
    todo = ["/js/main.js"]
    while todo:
        path = todo.pop()
        found.append(path)
        seller.link = seller.link or seller._open()
        seller.link.request("GET", path)
        text = seller.link.getresponse().read().decode("utf-8", "replace")
        for name in re.findall(r"""(?:from|import)\s*\(?\s*["'](\.{1,2}/[^"']+\.js)["']""", text):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
            if target not in found and target not in todo:
                todo.append(target)
    return found


def click(seller, chance):
    """One thing a seller does."""
    if chance < 0.05:
        for path in seller.files:
            seller.ask(FILES, "GET", path)
    elif chance < 0.85:
        name = random.choice(list(PAGES))
        for path in PAGES[name]:
            seller.ask("open a page", "GET", path)
        if name == "chat":
            seller.ask("ready-made question", "POST", "/api/chat/ready",
                       {"topic": random.choice(["today", "ads", "costs", "buyers"])})
    elif chance < 0.90:
        seller.ask("load an ad report", "POST", "/api/acquisition/ads", None, {"files": ("terms.csv", _report())})
    elif chance < 0.95:
        start = time.perf_counter()
        status, answer = seller.ask("start a finance check", "POST", "/api/recon/run", None, _finance())
        job = (answer or {}).get("job_id")
        while status == 200 and job:
            time.sleep(1.5)                     # as the page does
            status, answer = seller.ask("follow a check", "GET", f"/api/status/{job}")
            if status == 200 and (answer or {}).get("status") in ("done", "error"):
                seller.log(CHECK, time.perf_counter() - start, 200)
                break
            if time.perf_counter() - start > 120:
                seller.log(CHECK, 120, 0)
                break
    else:
        place = "/api/acquisition/pictures/amazon/B0ABCD1234"
        status, answer = seller.ask("load a photo", "POST", f"{place}/photos", None, {"photo": ("a.png", _photo())})
        for photo in (answer or {}).get("photos", [])[:1] if status == 200 else []:
            seller.ask("work on a photo", "DELETE", f"{place}/photos/{photo['id']}")


def work(seller, until):
    time.sleep(random.uniform(0, PAUSE[1]))
    while time.time() < until:
        click(seller, random.random())
        time.sleep(random.uniform(*PAUSE))


# ---------------------------------------------------------------------------
# The test
# ---------------------------------------------------------------------------
class Log:
    def __init__(self):
        self.lock, self.took, self.faults = threading.Lock(), defaultdict(list), Counter()

    def __call__(self, kind, seconds, status):
        with self.lock:
            if status == 429:                       # the limit of an account, not of the server
                self.faults["limit"] += 1
            elif status == 0 or status >= 500:
                self.faults["no answer" if status == 0 else f"HTTP {status}"] += 1
            else:
                self.took[kind].append(seconds)


def _at(values, share):
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * share))] if values else 0.0


def level(sellers, seconds):
    """Let these sellers work. Returns what was measured."""
    log, until = Log(), time.time() + seconds
    threads = []
    for seller in sellers:
        seller.log = log
        threads.append(threading.Thread(target=work, args=(seller, until), daemon=True))
        threads[-1].start()
    for thread in threads:
        thread.join(seconds + 200)
    quick = [s for kind, took in log.took.items() if kind not in APART for s in took]
    bad = sum(n for what, n in log.faults.items() if what != "limit")
    return {"answers": len(quick), "middle": _at(quick, 0.5), "slow": _at(quick, 0.95), "worst": max(quick, default=0),
            "bad": bad, "faults": dict(log.faults), "kinds": {k: (len(v), _at(v, 0.95)) for k, v in log.took.items()}}


def main():
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("url", help="address of the site")
    ask.add_argument("--email", help="email address of the owner")
    ask.add_argument("--sellers", default="5,10,20,40", help="how many at once, one try after the other")
    ask.add_argument("--seconds", type=int, default=90, help="how long each try lasts")
    ask.add_argument("--slow", type=float, default=2.0, help="how many seconds are too slow")
    given = ask.parse_args()
    steps = [int(n) for n in given.sellers.split(",")]
    owner = Seller(given.url.rstrip("/"), lambda *_: None)
    email = given.email or input("Email address of the owner: ").strip()
    password = getpass.getpass("Password of the owner: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
    _patiently(owner, "POST", "/api/login", {"email": email, "password": password}, what="sign-in failed")
    if not owner.cookie or owner.ask("setup", "GET", "/api/owner/accounts")[0] != 200:
        raise Refused("this is not the owner of the site, or the address does not start with https://")

    files, sellers, fits, stopped = site_files(owner), [], 0, ""
    try:
        for count in steps:
            print(f"\nInviting test sellers up to {count} …", flush=True)
            while len(sellers) < count:
                sellers.append(join(owner, given.url.rstrip("/"), uuid.uuid4().hex[:10], lambda *_: None))
                sellers[-1].files = files
            found = level(sellers, given.seconds)
            ok = found["slow"] <= given.slow and found["bad"] <= found["answers"] / 200
            print(f"{count:4d} at once: {found['answers']} answers, half within {found['middle']:.2f} s, 95 of 100 within "
                  f"{found['slow']:.2f} s, slowest {found['worst']:.1f} s, faults {found['faults'] or 'none'} → "
                  f"{'fast enough' if ok else 'TOO SLOW'}")
            for kind, (n, slow) in sorted(found["kinds"].items(), key=lambda k: -k[1][1])[:4]:
                print(f"       {kind}: {n} times, 95 of 100 within {slow:.2f} s")
            if not ok:
                stopped = f", and {count} are too many"
                break
            fits = count
    finally:
        print("\nDeleting the test sellers …", flush=True)
        for seller in sellers:
            gone, why = leave(seller)
            for _ in range(20):
                if gone:
                    break
                time.sleep(3)                       # work of theirs is still running
                gone, why = leave(seller)
            if not gone:
                print(f"  one is left ({why}). Block load-test-… on the owner page.")
    if not fits:
        print("\nEven the smallest number was too slow.")
    elif stopped:
        print(f"\n{fits} sellers can work at the same moment on this server{stopped}.")
    else:
        print(f"\nAt least {fits} sellers can work at the same moment on this server. Try more with --sellers.")


if __name__ == "__main__":
    try:
        main()
    except Refused as error:
        sys.exit(f"Stopped: {error}")
    except KeyboardInterrupt:
        sys.exit("Stopped.")
