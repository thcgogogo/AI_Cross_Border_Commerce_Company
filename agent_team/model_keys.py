"""
model_keys.py — 模型密钥: the seller's own API keys, entered, tested and removed on /model-keys
(step 1 of the Listing Studio). The provider charges the seller; the app adds nothing.

One key is one small encrypted file, <MEMORY_DIR>/model_keys/<account>.<provider>: outside the
database and its dumps, readable only by the user the app runs as. Encrypted with FERNET_KEYS
when set, else with a key made here and kept beside them, which protects a copied file and not
a copied folder. Whoever controls the server can read them, and the page says so.

A key is write-only: after saving, only its last four characters leave this module, except to
the provider itself. It is tested before it is stored and sent to one of the fixed addresses in
acquisition_packs/model_keys.yaml, never to one that was typed in. It works only for the account
that entered it (`payer`, then providers.paid_by).

Who pays for an account's work is answered here and nowhere else (`payer`). Where every seller's
own key pays (config.sellers_pay), the server's keys are for the owner's account alone; an account
without a key of its own gets no model, and `Payer.missing` says so in its words.

Nothing is cached, because several server processes share the folder: every use reads the file.
Nothing here logs a key; app._init_sentry keeps local variables out of error reports.
"""
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from . import acq_costs, acq_writer, config, metrics_store, operator_items, providers, site_owner
from .acq_costs import PackError, ProductError

log = logging.getLogger(__name__)

PACK = "model_keys"
OWN_SECRET = ".secret"
UNREADABLE = {"unreadable": True}


# ---------------------------------------------------------------------------
# The providers
# ---------------------------------------------------------------------------
def pack():
    return acq_costs.need(acq_costs.load_yaml(PACK), PACK, (
        "min_chars", "max_chars", "timeout_seconds", "providers"))


def validate_pack():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    for name, p in pack()["providers"].items():
        acq_costs.need(p, PACK, ("label", "uses", "refused", "limit", "found", "regions"))
        if name not in config.PROVIDERS:
            raise PackError(f"{PACK}.yaml: {name} is not a provider of config.PROVIDERS")
        if p.get("models"):
            acq_costs.need(p, PACK, ("uses_all", "guide"))
            acq_costs.need(p["models"], PACK, ("write", "small", "search"))
            # A price, because the seller is shown what it cost.
            if any((config.get_model(m) or {}).get("provider") != name
                   or not config.cost_cny(m, 1000, 1000) for m in p["models"].values()):
                raise PackError(f"{PACK}.yaml: {name}: a model is not in config.MODEL_CHOICES")
            acq_costs.need(p["guide"], PACK, ("steps", "free", "pages"))
            told = " ".join([*p["guide"]["steps"], p["guide"]["free"]])
            if not all(url.startswith("https://") and f"「{label}」" in told
                       for label, url in p["guide"]["pages"].items()):
                raise PackError(f"{PACK}.yaml: {name}: the guide has a wrong page")
        for one in p.get("refusals", []):
            acq_costs.need(one, PACK, ("says", "tell"))
            if not all(url.startswith("https://") and f"「{label}」" in one["tell"]
                       for label, url in one.get("link", {}).items()):
                raise PackError(f"{PACK}.yaml: {name}: a refusal has a wrong link")
        for region in p["regions"].values():
            acq_costs.need(region, PACK, ("label", "base", "check", "get"))
            if not all(url.startswith("https://") for url in
                       (region["base"], region["check"], region["get"], p["limit"][1])):
                raise PackError(f"{PACK}.yaml: {name}: addresses must start with https://")
            if urlsplit(region["base"]).netloc != urlsplit(region["check"]).netloc:
                raise PackError(f"{PACK}.yaml: {name}: a key is tested where it is used")


def pages():
    """{label: address} of the providers' own pages that a refusal names."""
    return {label: url for p in pack()["providers"].values() for one in p.get("refusals", [])
            for label, url in one.get("link", {}).items()}


def _provider(name):
    found = pack()["providers"].get(name)
    if not found:
        raise ProductError("没有这个服务商。", 404)
    return found


# ---------------------------------------------------------------------------
# The files
# ---------------------------------------------------------------------------
def folder():
    return os.path.join(config.data_path("MEMORY_DIR", "memory_store"), "model_keys")


def _owner(company_id):
    """The account's email. A key is bound to it and not to a number, because the numbers start
    again when the database is replaced."""
    email = (metrics_store.get_company_account_email(company_id) or "").strip().lower()
    if not email:
        raise ProductError("功能暂不可用。", 503)
    return email


def _path(owner, provider):
    return os.path.join(folder(), f"{hashlib.sha256(owner.encode()).hexdigest()[:32]}.{provider}")


def files(company_id):
    """The key files of one account and its notice, for deleting the account."""
    owner = _owner(company_id)
    return [path for path in (_path(owner, p) for p in (*config.PROVIDERS, NOTICE))
            if os.path.isfile(path)]


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _put(path, data, *, replace=True):
    """Write a file only this user can read, whole or not at all. Without `replace` the first of
    two writers wins."""
    os.makedirs(folder(), mode=0o700, exist_ok=True)
    draft = f"{path}.{secrets.token_hex(6)}.tmp"
    try:
        with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(data)
        if replace:
            os.replace(draft, path)
        else:
            with contextlib.suppress(FileExistsError):
                os.link(draft, path)
    finally:
        if os.path.exists(draft):
            os.unlink(draft)


def _cipher(create=False):
    """FERNET_KEYS first, then the key made here, so either can be added or rotated later."""
    keys, path = list(config.fernet_keys()), os.path.join(folder(), OWN_SECRET)
    own = _read(path)
    if own is None and create and not keys:
        _put(path, Fernet.generate_key(), replace=False)
        own = _read(path)
    if own:
        keys.append(own.strip())
    return MultiFernet([Fernet(k) for k in keys]) if keys else None


def _load(owner, provider):
    """What is stored: None, UNREADABLE, or {owner, provider, region, api_key, checked_on, ok}."""
    try:
        sealed = _read(_path(owner, provider))
        if sealed is None:
            return None
        cipher = _cipher()
        kept = json.loads(cipher.decrypt(sealed)) if cipher else UNREADABLE
    except (OSError, ValueError, InvalidToken):
        return UNREADABLE
    # The content says whose it is, so a renamed file does not change hands.
    if (kept.get("owner"), kept.get("provider")) != (owner, provider) \
            or kept.get("region") not in _provider(provider)["regions"]:
        return UNREADABLE
    return kept


def _store(owner, provider, region, api_key, ok):
    kept = {"owner": owner, "provider": provider, "region": region, "api_key": api_key,
            "checked_on": operator_items.business_today().isoformat(), "ok": ok}
    try:
        _put(_path(owner, provider), _cipher(create=True).encrypt(json.dumps(kept).encode()))
    except (OSError, ValueError) as e:
        log.error("model key not stored: %s", type(e).__name__)
        raise ProductError("没有保存：服务器写不进密钥文件夹（memory_store/model_keys）。"
                           if not config.is_production() or site_owner.is_owner_email(owner) else
                           f"没有保存：这个站点现在存不了密钥，{site_owner.OWNERS_TURN}", 503) from None


# ---------------------------------------------------------------------------
# The test
# ---------------------------------------------------------------------------
def _accepted(provider, region, api_key):
    """Whether the provider takes this key: True, False, or None when it gave no clear answer.
    Asks for the list of models, which runs none of them."""
    p = _provider(provider)
    try:
        answer = httpx.get(p["regions"][region]["check"], follow_redirects=False,
                           timeout=pack()["timeout_seconds"],
                           headers={"Authorization": f"Bearer {api_key}",
                                    "Accept": "application/json"})
        if answer.status_code in (401, 403):
            return False
        found = answer.json() if answer.status_code == 200 else None
        for step in p["found"]:
            found = found.get(step) if isinstance(found, dict) else None
    except (httpx.HTTPError, ValueError) as e:
        log.warning("model key test failed: %s", type(e).__name__)      # never what was sent
        return None
    if not isinstance(found, list):
        log.warning("model key test: status %s without a list", answer.status_code)
        return None
    return True


def _no_answer(p, then):
    return ProductError(f"没有测成{then}：{p['label']}没有正常回应。这不等于密钥有错，请过一会儿再试。", 502)


# ---------------------------------------------------------------------------
# What the page does
# ---------------------------------------------------------------------------
def save(company_id, provider, data):
    """Test a key and keep it when the provider takes it. It replaces the one before."""
    rules, p, owner = pack(), _provider(provider), _owner(company_id)
    region, api_key = data.get("region"), data.get("api_key")
    if not isinstance(region, str) or region not in p["regions"]:
        raise ProductError("请选择密钥所在的地区。")
    api_key = api_key.strip() if isinstance(api_key, str) else ""
    if not api_key:
        raise ProductError("请粘贴密钥。")
    if not re.fullmatch(r"[!-~]+", api_key):
        raise ProductError("密钥里不能有空格、换行或中文。请只粘贴密钥本身，不要带「Bearer」。")
    if not rules["min_chars"] <= len(api_key) <= rules["max_chars"]:
        raise ProductError("密钥的长度不对，请检查有没有复制完整。")
    ok = _accepted(provider, region, api_key)
    if ok is None:
        raise _no_answer(p, "，也没有保存")
    if not ok:
        raise ProductError(f"没有保存：{p['label']}不接受这个密钥。请检查有没有复制完整，地区选得对不对。"
                           + p["refused"])
    _store(owner, provider, region, api_key, True)
    forget_notice(company_id)           # a new key: should it fail too, the seller hears of it


def check(company_id, provider):
    """Test the stored key again and keep the answer."""
    p, owner = _provider(provider), _owner(company_id)
    kept = _load(owner, provider)
    if kept is None:
        raise ProductError("还没有保存密钥。", 404)
    if kept is UNREADABLE:
        raise ProductError(_unreadable(p))
    ok = _accepted(provider, kept["region"], kept["api_key"])
    if ok is None:
        raise _no_answer(p, "")
    if _load(owner, provider) == kept:          # not deleted or replaced while we asked
        _store(owner, provider, kept["region"], kept["api_key"], ok)


def delete(company_id, provider):
    _provider(provider)
    try:
        os.unlink(_path(_owner(company_id), provider))
    except FileNotFoundError:
        pass


def _unreadable(p):
    return f"你存的{p['label']}密钥读不出来了，可能是服务器的加密设置变了。请在「设置」页面重新填写，或者删除它。"


def of(company_id):
    """{provider: (key, address)}: this account's own keys, for providers.own_keys. When one that
    writing needs cannot be read, that is an error: going on would spend the server's key."""
    owner, out = _owner(company_id), {}
    writing = {m["provider"] for m in config.MODEL_CHOICES if m.get("kind", "text") == "text"}
    for name, p in pack()["providers"].items():
        kept = _load(owner, name)
        if kept is UNREADABLE and name in writing:
            raise ProductError(_unreadable(p))
        if kept and kept is not UNREADABLE:
            out[name] = (kept["api_key"], p["regions"][kept["region"]]["base"])
    return out


def works(company_id):
    """Whether the account has a key of its own that can write: the provider took it when it was
    last tested, and has not refused it at work since."""
    if standing_notice(company_id):
        return False
    owner = _owner(company_id)
    kept = [_load(owner, name) for name, p in pack()["providers"].items() if p.get("models")]
    return any(k and k is not UNREADABLE and k["ok"] for k in kept)


def payer(company_id, own=False):
    """Who pays for the model calls of an account's work: a providers.Payer.

    `own` is for the work that has always used the account's own key first: the texts of 商品素材
    and 获客, and 聊天. A key of theirs that cannot be read is an error. Reports ask without it, and
    then only a seller who has to pay is asked for a key."""
    if not config.sellers_pay() or (company_id and site_owner.is_owner(company_id)):
        return providers.Payer(of(company_id) if own else None, server=True)
    if not company_id:
        return providers.Payer(missing=providers.NOBODY)
    if config.local_model_mode():
        return providers.Payer()                # a model on this computer costs nobody anything
    try:
        keys = of(company_id)
    except ProductError as e:
        if own:
            raise
        return providers.Payer(missing=str(e))
    rules = pack()["providers"]
    ready = any(rules[name].get("models") for name in keys)
    return providers.Payer(keys, missing="" if ready else providers.NO_KEY)


def missing(company_id):
    """Why no model can work for this account, in its words, or "" when one can. Asked before a
    piece of work that needs a model starts, and before its files are read."""
    return payer(company_id).missing


@contextlib.contextmanager
def account(company_id, who=None):
    """Model calls inside are paid by this account (`who`, or `payer`). Every thread and every
    timed job opens it itself, because neither sees what the request before it had open. A model
    that answers on the seller's key ends the notice that one did not."""
    who = who or payer(company_id)
    try:
        with providers.paid_by(who):
            yield who
    finally:
        if who.answered and not who.refused:
            forget_notice(company_id)


# ---------------------------------------------------------------------------
# The notice that timed work found no key that works
# ---------------------------------------------------------------------------
# One file beside the keys, there from the first such work until a key works again. The seller
# gets one message for all of that time.
NOTICE = "notice"


def start_notice(company_id, what, why):
    """Remember it, and return the id of the notice when this is the first time, else None."""
    path, mine = _path(_owner(company_id), NOTICE), secrets.token_hex(8)
    if _read(path) is None:
        _put(path, json.dumps({"id": mine, "what": what, "why": why,
                               "on": operator_items.business_today().isoformat()}).encode(),
             replace=False)
    return mine if _notice(company_id).get("id") == mine else None


def _notice(company_id):
    try:
        kept = json.loads(_read(_path(_owner(company_id), NOTICE)) or b"null")
    except (OSError, ValueError, ProductError):
        return {}
    return kept if isinstance(kept, dict) else {}


def standing_notice(company_id):
    """{what, why, on} for the pages, or None. A page must not fail over it."""
    kept = _notice(company_id) if config.sellers_pay() else {}
    return {k: str(kept.get(k, "")) for k in ("what", "why", "on")} if kept else None


def forget_notice(company_id):
    with contextlib.suppress(OSError, ProductError):
        os.unlink(_path(_owner(company_id), NOTICE))


def _shown(kept, p):
    """A stored key as the page may see it."""
    if kept is None or kept is UNREADABLE:
        return kept
    return {"last4": kept["api_key"][-4:], "region": kept["region"], "ok": kept["ok"],
            "region_label": p["regions"][kept["region"]]["label"],
            "checked_on": kept["checked_on"]}


def _writer(company_id):
    """The model that writes for this account and whose key pays: {label, own}, or None."""
    try:
        who = payer(company_id, own=True)
    except ProductError:
        return None
    with providers.paid_by(who):
        name = acq_writer.model()
    if name is None:
        return None
    return {"label": _label(name), "own": config.provider_for(name) in who.keys}


def _label(model_id):
    return (config.get_model(model_id) or {}).get("label", model_id)


def cost(company_id):
    """What the AI has cost this account this month, roughly: list prices, in ¥."""
    today = operator_items.business_today()
    start = datetime(today.year, today.month, 1, tzinfo=config.app_timezone())
    return {"month": f"{today.year} 年 {today.month} 月",
            "yuan": round(metrics_store.model_cost_since(
                company_id, start.astimezone(timezone.utc).replace(tzinfo=None)), 2)}


def payload(company_id):
    owner, who = _owner(company_id), payer(company_id)
    all_of_it = not who.server          # this account's key pays for everything the AI does
    with providers.paid_by(who):
        return {"writer": _writer(company_id), "all": all_of_it, "missing": who.missing,
                "notice": standing_notice(company_id),
                "seller": not site_owner.runs_it(company_id),
                "cost": cost(company_id), "providers": [
            {"key": name, "label": p["label"], "limit": p["limit"],
             "uses": p.get("uses_all") if all_of_it and p.get("uses_all") else p["uses"],
             "models": [_label(m) for m in dict.fromkeys((p.get("models") or {}).values())],
             "guide": p.get("guide"),
             "regions": [{"key": k, "label": r["label"], "get": r["get"]}
                         for k, r in p["regions"].items()],
             "server": providers.server_key(name) is not None,
             "saved": _shown(_load(owner, name), p)}
            for name, p in pack()["providers"].items()]}
