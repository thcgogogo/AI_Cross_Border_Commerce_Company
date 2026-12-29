"""
test_photos_wait.py — photos wait for each other, so that a few sellers cannot fill the memory of a
small server at the same moment.

    .venv/bin/python -m pytest tests/test_photos_wait.py -v
"""
import threading
import time

import pytest

from agent_team import acq_pictures, db


@pytest.mark.parametrize("work", ["photos that arrive", "pictures that are drawn"])
def test_one_photo_is_open_at_a_time(work, tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    at_once, most, lock = [0], [0], threading.Lock()

    def slow(*_args, **_kwargs):
        with lock:
            at_once[0] += 1
            most[0] = max(most[0], at_once[0])
        time.sleep(0.05)
        with lock:
            at_once[0] -= 1
        raise acq_pictures.ProductError("stop here")
    monkeypatch.setattr(acq_pictures, "_product", lambda *_: None)
    monkeypatch.setattr(acq_pictures, "read_photo", slow)
    monkeypatch.setattr(acq_pictures, "_photo", slow)
    refused = []

    def seller(n):
        try:
            if work == "photos that arrive":
                acq_pictures.add_photo(1, "amazon", "B0ABCD1234", b"photo %d" % n, "a.jpg")
            else:
                acq_pictures.draw(1, {}, {"photo": "x"}, {})
        except acq_pictures.ProductError:
            refused.append(n)
    threads = [threading.Thread(target=seller, args=(n,)) for n in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(refused) == 5 and most[0] == 1
