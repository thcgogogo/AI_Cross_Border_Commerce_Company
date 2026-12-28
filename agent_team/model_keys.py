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
that entered it (`of`, then providers.own_keys); without one, the server's .env key is used.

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
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from . import acq_costs, acq_writer, config, metrics_store, operator_items, providers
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
    """The key files of one account, for deleting the account."""
    owner = _owner(company_id)
    return [path for path in (_path(owner, p) for p in config.PROVIDERS) if os.path.isfile(path)]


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
        raise ProductError("没有保存：服务器写不进密钥文件夹（memory_store/model_keys）。", 503) from None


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
        keys = of(company_id)
    except ProductError:
        return None
    with providers.own_keys(keys):
        name = acq_writer.model()
    if name is None:
        return None
    label = next((m["label"] for m in config.MODEL_CHOICES if m["id"] == name), name)
    return {"label": label, "own": config.provider_for(name) in keys}


def payload(company_id):
    owner = _owner(company_id)
    return {"writer": _writer(company_id), "providers": [
        {"key": name, "label": p["label"], "uses": p["uses"], "limit": p["limit"],
         "regions": [{"key": k, "label": r["label"], "get": r["get"]}
                     for k, r in p["regions"].items()],
         "server": providers.server_key(name) is not None,
         "saved": _shown(_load(owner, name), p)}
        for name, p in pack()["providers"].items()]}
