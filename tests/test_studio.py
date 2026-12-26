"""
test_studio.py — 商品素材 (/studio): listing text and pictures as a section of its own.

  - Its page and its place in the menu; 获客 only links to it.
  - Its list of products: the 产品成本表 and what the seller adds here, which needs no costs and,
    before the product is in the store, no ID.
  - A product added here never shows up in the 产品成本表 or among the diagnoses.
  - Text and photos of a product without an ID follow it to the ID it gets later.
  - Deleting one takes its text and its photos along, and nothing else.
  - One account never sees or changes the products of another.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_studio.py -v
"""
import io
import os
import sys
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_costs, acq_pictures, db, operator_items, studio  # noqa: E402
from agent_team.models import AcqAction, AcqDraft, AcqProduct  # noqa: E402
from tests.test_acquisition_listing import CURRENT, GOOD, _fallen, use  # noqa: E402,F401
from tests.test_acquisition_traffic import (ASIN, _client, _on, _overview, _product,  # noqa: E402
                                            _row, _traffic, client)  # noqa: F401

URL = "/api/studio/products"
OTHER = "B0STUDIO01"
CUP = {"platform": "amazon", "name": "不锈钢保温杯"}


@pytest.fixture(autouse=True)
def photos_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


def _source(name):
    with open(os.path.join(ROOT, "frontend/js", name), encoding="utf-8") as fh:
        return fh.read()


def _add(client, status=200, **change):
    r = client.post(URL, json={**CUP, **change})
    assert r.status_code == status, r.get_json()
    return r.get_json()["product_id"] if status == 200 else r.get_json()


def _edit(client, code, status=200, platform="amazon", **change):
    r = client.post(f"{URL}/{platform}/{code}", json={"name": CUP["name"], **change})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _list(client):
    return {p["product_id"]: p for p in client.get("/api/studio").get_json()["products"]}


def _listing(client, code):
    return client.get(f"/api/acquisition/listing?product={code}")


def _save(client, code, status=200, **change):
    r = client.post(f"/api/acquisition/listing/{code}", data={**CURRENT, **change})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _draft(client, use, code):
    use(GOOD)
    _save(client, code)
    assert client.post(f"/api/acquisition/listing/{code}/draft").status_code == 202


def _photo(client, code, platform="amazon"):
    raw = io.BytesIO()
    image = Image.new("RGB", (900, 1200), (250, 250, 250))
    image.paste((30, 60, 120), (300, 200, 600, 1000))
    image.save(raw, "JPEG")
    raw.seek(0)
    r = client.post(f"/api/acquisition/pictures/{platform}/{code}/photos",
                    data={"photo": (raw, "front.jpg")})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _pictures(client, code, platform="amazon"):
    return client.get(f"/api/acquisition/pictures/product?platform={platform}&product_id={code}")


def _files():
    return [name for _dir, _dirs, names in os.walk(os.environ["DATA_DIR"]) for name in names]


# ---- the page --------------------------------------------------------------------------
def test_it_is_a_section_of_its_own(client):
    for path in ("/studio", "/studio/pictures"):
        assert client.get(path).status_code == 200
        assert app.app.test_client().get(path).status_code == 302
    main = _source("main.js")
    assert main.count('{ path: "/studio", label: "商品素材" }') == 2            # top bar and sheet
    assert "studio" not in main.split("const AGENTS_PATHS = [", 1)[1].split("]", 1)[0]


def test_acquisition_only_links_to_it():
    page = _source("views/acquisition.js")
    assert "listingCard" not in page and "picturesCard" not in page
    for name in ("views/acquisition_traffic.js", "views/acquisition_ads.js"):
        assert "/studio?product=" in _source(name)
    here = _source("views/studio.js")
    assert "listingCard(" in here and "picturesCard(" in here


def test_signed_out_gets_nothing(client):
    nobody = app.app.test_client()
    assert nobody.get("/api/studio").status_code == 401
    assert nobody.post(URL, json=CUP).status_code == 401
    assert nobody.post(f"{URL}/amazon/{ASIN}", json=CUP).status_code == 401
    assert nobody.delete(f"{URL}/amazon/{ASIN}").status_code == 401


# ---- the list ----------------------------------------------------------------------------
def test_the_cost_sheet_and_what_is_added_here_are_one_list(client):
    _add(client, product_id=f" {OTHER.lower()} ")
    _add(client, platform="tiktok", product_id="1729384756012345678", name="杯子")
    found = _list(client)
    assert {c: (p["platform"], p["in_sheet"], p["no_id"]) for c, p in found.items()} == {
        ASIN: ("amazon", True, False), OTHER: ("amazon", False, False),
        "1729384756012345678": ("tiktok", False, False)}
    listed = client.get("/api/acquisition/listing").get_json()["products"]
    assert [(p["product_id"], p["name"]) for p in listed] == [(ASIN, "瑜伽垫"),
                                                             (OTHER, "不锈钢保温杯")]
    tiktok = client.get("/api/acquisition/pictures?platform=tiktok").get_json()["products"]
    assert [p["name"] for p in tiktok] == ["杯子"]


def test_a_product_added_here_stays_out_of_acquisition(client):
    _fallen(client)
    before = _overview(client)
    _add(client, product_id=OTHER)
    assert _overview(client) == before
    diagnosed = client.get("/api/acquisition/traffic").get_json()
    assert OTHER not in str(diagnosed)
    with db.session_scope() as s:
        assert [p.product_id for p in s.query(AcqProduct)] == [ASIN]


def test_what_lost_orders_comes_first_and_the_added_ones_last(client):
    _add(client, product_id=OTHER)
    _fallen(client)
    listed = client.get("/api/acquisition/listing").get_json()["products"]
    assert [(p["product_id"], p["suggested"]) for p in listed] == [(ASIN, True), (OTHER, False)]


@pytest.mark.parametrize("change, said", [
    ({"name": " "}, "请填写商品名称"), ({"name": "x" * 256}, "商品名称太长"),
    ({"product_id": "B0"}, "ASIN 的格式不对"), ({"platform": "ebay"}, "请选择平台"),
    ({"platform": ["amazon"]}, "请选择平台"), ({"name": None}, "请填写商品名称"),
    ({"product_id": ["B0"]}, "ASIN 的格式不对"), ({"product_id": "NEW-12345678"}, "ASIN 的格式不对")])
def test_a_product_that_cannot_be_right_is_refused(client, change, said):
    assert said in _add(client, 400, **change)["error"]
    assert list(_list(client)) == [ASIN]


def test_a_product_is_in_the_list_once(client):
    _add(client, 409, product_id=ASIN)                                  # in the cost sheet
    _add(client, product_id=OTHER)
    _add(client, 409, product_id=OTHER)
    _product(client, OTHER, name="")                                    # costs come later
    found = _list(client)
    assert list(found) == [ASIN, OTHER] and found[OTHER]["in_sheet"]
    assert found[OTHER]["name"] == "不锈钢保温杯"                          # the only name it has
    assert _listing(client, OTHER).get_json()["product"]["name"] == "不锈钢保温杯"


def test_two_products_without_an_id_are_two_products(client):
    codes = {_add(client), _add(client)}
    assert len(codes) == 2 and all(studio.no_id(c) for c in codes)
    for pack in acq_costs.platform_packs().values():                    # no real ID looks so
        problems = []
        assert acq_costs._product_id(codes.copy().pop(), pack, problems, False) is None


# ---- working on a product without costs --------------------------------------------------
def test_a_listing_is_written_for_a_product_without_costs(client, use, monkeypatch):
    code = _add(client, product_id=OTHER)
    page = _listing(client, code).get_json()
    assert page["product"] == {"product_id": OTHER, "name": CUP["name"], "no_id": False}
    _draft(client, use, code)
    page = _listing(client, code).get_json()
    assert page["draft"]["title"]["text"] == GOOD["title"]["text"]
    r = client.post(f"/api/acquisition/listing/{code}/live")
    assert r.status_code == 200 and r.get_json()["live_on"]
    result = _overview(client)["results"][0]
    assert (result["title"], result["where"], result["before"]) == (CUP["name"], OTHER, None)
    today = operator_items.business_today()
    later = (today + timedelta(days=1), today + timedelta(days=28))
    _on(monkeypatch, later[1] + timedelta(days=3))
    _traffic(client, _row(4000, 200, asin=OTHER))         # the four weeks before it went live
    _traffic(client, _row(4000, 400, asin=OTHER), period=later)
    result = _overview(client)["results"][0]
    assert (result["title"], result["state"]) == (CUP["name"], "better")


def test_a_product_that_is_not_in_the_store_cannot_be_live(client, use):
    code = _add(client)
    assert _listing(client, code).get_json()["product"]["no_id"] is True
    _draft(client, use, code)
    r = client.post(f"/api/acquisition/listing/{code}/live")
    assert r.status_code == 400 and "填上 ASIN" in r.get_json()["error"]
    with db.session_scope() as s:
        assert s.query(AcqAction).count() == 0
    assert _edit(client, code, product_id=OTHER)["product_id"] == OTHER
    assert client.post(f"/api/acquisition/listing/{OTHER}/live").status_code == 200


def test_pictures_without_an_id_leave_it_out_of_the_name(client):
    code = _add(client)
    page = _photo(client, code)
    assert page["product"] == {"platform": "amazon", "product_id": code, "name": CUP["name"]}
    assert acq_pictures._asin("amazon", code) == "" and acq_pictures._asin("amazon", ASIN) == ASIN


def test_pictures_use_the_facts_of_the_text(client):
    code = _add(client)
    _save(client, code)
    assert _photo(client, code)["known"] == _listing(client, code).get_json()["inputs"]["facts"]


# ---- changing and deleting ------------------------------------------------------------------
def test_text_and_photos_follow_a_product_to_its_id(client, use):
    code = _add(client)
    _draft(client, use, code)
    photo = _photo(client, code)["photos"][0]["id"]
    page = _edit(client, code, name="保温杯 500 毫升", product_id=OTHER)
    assert page["product_id"] == OTHER
    assert [(p["product_id"], p["name"]) for p in page["products"]] == [
        (ASIN, "瑜伽垫"), (OTHER, "保温杯 500 毫升")]
    assert _listing(client, OTHER).get_json()["draft"]["title"]["text"] == GOOD["title"]["text"]
    assert [p["id"] for p in _pictures(client, OTHER).get_json()["photos"]] == [photo]
    assert _listing(client, code).status_code == _pictures(client, code).status_code == 404


def test_a_new_name_keeps_the_id(client):
    code = _add(client)
    assert _edit(client, code, name="杯子")["product_id"] == code
    assert _edit(client, code, name="杯子", product_id=" ")["product_id"] == code
    assert _list(client)[code]["name"] == "杯子"
    assert "请填写商品名称" in _edit(client, code, 400, name="")["error"]


def test_the_id_may_be_one_the_cost_sheet_has(client):
    code = _add(client)
    _save(client, code)
    _edit(client, code, product_id=ASIN)
    assert list(_list(client)) == [ASIN] and _list(client)[ASIN]["name"] == "瑜伽垫"
    assert _listing(client, ASIN).get_json()["inputs"]["facts"]


def test_an_id_with_work_of_its_own_is_not_overwritten(client):
    code = _add(client)
    _save(client, code)
    _save(client, ASIN, title="Another Mat")
    assert "已经用了这个编号" in _edit(client, code, 409, product_id=ASIN)["error"]
    assert _listing(client, ASIN).get_json()["inputs"]["title"] == "Another Mat"
    assert _listing(client, code).get_json()["inputs"]["title"] == CURRENT["title"]


@pytest.mark.parametrize("state", ["writing", "used"])
def test_an_id_stays_while_something_depends_on_it(client, state):
    code = _add(client, product_id=OTHER)
    _save(client, code)
    with db.session_scope() as s:
        s.query(AcqDraft).filter_by(product_id=code, kind="listing").update({"state": state})
    _edit(client, code, 409, product_id="B0STUDIO02")
    assert _edit(client, code, name="杯子")["product_id"] == code        # the name may change


def test_deleting_takes_the_text_and_the_photos(client):
    code, kept = _add(client), _add(client, product_id=OTHER)
    for one in (code, kept):
        _save(client, one)
    _photo(client, kept)
    before = sorted(_files())
    _photo(client, code)
    assert len(_files()) > len(before)
    assert client.delete(f"{URL}/amazon/{code}").status_code == 200
    assert sorted(_files()) == before and list(_list(client)) == [ASIN, OTHER]
    with db.session_scope() as s:
        assert {d.product_id for d in s.query(AcqDraft)} == {OTHER}
    assert client.delete(f"{URL}/amazon/{code}").status_code == 404


def test_the_same_number_on_two_platforms_is_two_products(client):
    number = "1234567890"                                              # an ASIN can be all digits
    _add(client, product_id=number)
    _add(client, platform="tiktok", product_id=number)
    _save(client, number)
    assert client.delete(f"{URL}/tiktok/{number}").status_code == 200
    assert _listing(client, number).get_json()["inputs"]["title"] == CURRENT["title"]


def test_the_cost_sheet_is_changed_only_there(client):
    assert client.delete(f"{URL}/amazon/{ASIN}").status_code == 409
    _edit(client, ASIN, 404, name="x")
    _add(client, product_id=OTHER)
    row = _product(client, OTHER, name="杯子")
    assert client.delete(f"{URL}/amazon/{OTHER}").status_code == 409
    assert client.delete(f"/api/acquisition/products/{row}").status_code == 200
    assert _list(client)[OTHER]["name"] == CUP["name"]                  # still in this list


def test_another_account_sees_and_changes_nothing(client):
    code = _add(client, product_id=OTHER)
    _save(client, code)
    stranger = _client("b@example.com")
    assert _list(stranger) == {}
    assert _listing(stranger, code).status_code == 404
    _edit(stranger, code, 404, name="x")
    assert stranger.delete(f"{URL}/amazon/{code}").status_code == 404
    assert _add(stranger, product_id=OTHER) == OTHER                    # each has its own list
    assert _listing(stranger, code).get_json()["inputs"] is None
    assert _list(client)[code]["name"] == CUP["name"]


@pytest.mark.parametrize("platform", ["ebay", "AMAZON", "x"])
def test_an_unknown_platform_is_refused(client, platform):
    assert client.delete(f"{URL}/{platform}/{ASIN}").status_code == 404
    _edit(client, ASIN, 400, platform=platform)


def test_names_are_encrypted_and_a_lost_key_breaks_nothing(client, monkeypatch):
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    code = _add(client, product_id=OTHER)
    with db.session_scope() as s:
        assert "name" not in s.query(AcqDraft).one().facts_json
    assert _list(client)[code]["name"] == CUP["name"]
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    assert _list(client)[code]["name"] == OTHER                         # the ID is all that is left
