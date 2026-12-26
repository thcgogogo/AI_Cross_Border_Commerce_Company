"""
studio.py — 商品素材 (`/studio`): writing a product's listing text and making its pictures. A section
of its own, beside 获客 and 工作流.

This file owns the list of products the section works on: every product of the 产品成本表, and those
the seller adds here. One added here needs a platform and a name. It needs no costs, so it is not
part of the 产品成本表 and never counts there, and it needs no ID as long as it is not in the store
yet: it then has a stand-in (`no_id`) until the seller types the real one.

One product added here is one `acq_drafts` row of kind `product`, with its name in `facts_json`. The
work itself is in acq_listing.py (Listing 改进, Amazon), acq_pictures.py (商品图片) and acq_videos.py
(商品视频), which keep their rows under the same platform and product ID. A product that is in both
lists is shown once, as the 产品成本表 has it.
"""
import uuid
from datetime import datetime

from . import acq_costs, acq_drafts
from .acq_costs import ProductError
from .acq_imports import AMAZON
from .db import session_scope
from .models import (ACQ_DRAFT_SAVED, ACQ_DRAFT_USED, ACQ_DRAFT_WRITING, ACQ_LISTING, ACQ_PICTURES,
                     ACQ_PRODUCT, ACQ_VIDEOS, AcqDraft)

STAND_IN = "NEW-"           # no store has an ID like this: ASINs have no dash, TikTok IDs no letters
CURRENCY = "USD"            # of a product added here: the text rules are those of Amazon's US site
KINDS = (ACQ_PRODUCT, ACQ_LISTING, ACQ_PICTURES, ACQ_VIDEOS)
MISSING = "没有这个商品，请刷新页面。"


def no_id(product_id):
    """Whether this is only a stand-in for an ID the seller does not have yet."""
    return product_id.startswith(STAND_IN)


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------
def _rows(session, company_id, platform, product_id, kinds=(ACQ_PRODUCT,)):
    return session.query(AcqDraft).filter(
        AcqDraft.company_id == company_id, AcqDraft.platform == platform,
        AcqDraft.product_id == product_id, AcqDraft.kind.in_(kinds))


def added(company_id, platform):
    """{product ID: name} of the products added here."""
    with session_scope() as session:
        return {row.product_id: (acq_drafts.read(row.facts_json) or {}).get("name")
                or row.product_id
                for row in session.query(AcqDraft).filter_by(
                    company_id=company_id, platform=platform, kind=ACQ_PRODUCT)
                .order_by(AcqDraft.id)}


def names(company_id, platform):
    """{product ID: name} of every product: the 产品成本表 first, then those added here."""
    own, sheet = added(company_id, platform), {}
    for row in acq_costs.cost_rows(company_id, platform):
        sheet[row["product_id"]] = sheet.get(row["product_id"]) or row["name"]
    return {**{code: name or own.get(code) or code for code, name in sheet.items()},
            **{code: name for code, name in own.items() if code not in sheet}}


def payload(company_id):
    """Every product, and what the form for a new one needs."""
    packs, products = acq_costs.platform_packs(), []
    for key, pack in packs.items():
        with session_scope() as session:
            sheet = acq_costs.listed_ids(session, company_id, key)
        products += [{"platform": key, "platform_label": pack["label"], "product_id": code,
                      "name": name, "no_id": no_id(code), "in_sheet": code in sheet}
                     for code, name in names(company_id, key).items()]
    return {"products": products,
            "platforms": [{"key": k, "label": p["label"], "id_label": p["id_label"],
                           "id_hint": p["id_hint"]} for k, p in packs.items()]}


# ---------------------------------------------------------------------------
# What the seller changes
# ---------------------------------------------------------------------------
def _typed(data, platform, now=None):
    """(product ID, name). Without an ID the product keeps the one it has `now`, or gets a
    stand-in."""
    pack, problems = acq_costs.platform_packs().get(acq_costs.as_text(platform)), []
    if pack is None:
        raise ProductError("请选择平台。")
    name = acq_drafts.line(data.get("name"), "商品名称", 255, problems)
    if not name:
        problems.append("请填写商品名称。")
    code = now or f"{STAND_IN}{uuid.uuid4().hex[:8].upper()}"
    if acq_costs.as_text(data.get("product_id")):
        code = acq_costs._product_id(data["product_id"], pack, problems, False)
    if problems:
        raise ProductError(problems)
    return code, name


def add(company_id, data):
    """Add a product: {platform, name, product_id or nothing}. Returns its ID."""
    platform = acq_costs.as_text(data.get("platform"))
    code, name = _typed(data, platform)
    with session_scope() as session:
        if code in acq_costs.listed_ids(session, company_id, platform) \
                or _rows(session, company_id, platform, code).count():
            raise ProductError("这个商品已经在列表里了。", 409)
        session.add(AcqDraft(company_id=company_id, platform=platform, product_id=code,
                             kind=ACQ_PRODUCT, state=ACQ_DRAFT_SAVED,
                             facts_json=acq_drafts.write({"name": name})))
    return code


def edit(company_id, platform, product_id, data):
    """Change the name or the ID of a product added here: {name, product_id}. Its text and its
    photos go with it to the new ID. Returns the ID it has now."""
    code, name = _typed(data, platform, product_id)
    with session_scope() as session:
        if not _rows(session, company_id, platform, product_id).count():
            raise ProductError(MISSING, 404)
        if code != product_id:
            if _rows(session, company_id, platform, code, KINDS).count():
                raise ProductError("另一个商品已经用了这个编号，它有自己的文案或照片。", 409)
            work = _rows(session, company_id, platform, product_id, KINDS)
            if work.filter(AcqDraft.state.in_((ACQ_DRAFT_WRITING, ACQ_DRAFT_USED))).count():
                raise ProductError("正在写新文案，或者文案已经上线，现在不能改编号。", 409)
            work.update({"product_id": code}, synchronize_session=False)
        _rows(session, company_id, platform, code).update(
            {"facts_json": acq_drafts.write({"name": name}), "updated_at": datetime.utcnow()},
            synchronize_session=False)
    return code


def remove(company_id, platform, product_id):
    """Forget a product added here, with its text, its reviews, its photos and its videos."""
    from . import acq_listing, acq_pictures, acq_videos             # they read the list above
    with session_scope() as session:
        if product_id in acq_costs.listed_ids(session, company_id, platform):
            raise ProductError("这个商品在「获客」的产品成本表里，请到那里删除。", 409)
        if not _rows(session, company_id, platform, product_id).count():
            raise ProductError(MISSING, 404)
    acq_pictures.delete(company_id, platform, product_id)
    acq_videos.delete(company_id, platform, product_id)
    if platform == AMAZON:
        acq_listing.delete(company_id, product_id)
    with session_scope() as session:
        _rows(session, company_id, platform, product_id).delete(synchronize_session=False)
