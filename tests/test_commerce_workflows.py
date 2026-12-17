"""Fusion task selection resolves only shipped, authenticated business pipelines."""
import app


def test_catalogue_and_start_routes_require_owner():
    client = app.app.test_client()
    assert client.get("/api/workflows").status_code == 401
    assert client.post("/api/fusion/chat", json={"text": "/workflow settlement"}).status_code == 401
    for spec in app.commerce_workflows.catalogue()["workflows"]:
        assert client.post(spec["endpoint"]).status_code == 401, spec["id"]


def test_catalogue_matches_real_workflows_and_named_commands(monkeypatch):
    monkeypatch.setattr(app, "_current_customer", lambda: {"id": "account-A", "email": "a@test"})
    client = app.app.test_client()
    catalogue = client.get("/api/workflows").get_json()
    by_id = {item["id"]: item for item in catalogue["workflows"]}
    assert set(by_id) == ({"settlement", "ar", "cash", "market_intel", "report", "import"}
                          | set(app.crossborder_orchestrator.REGISTRY))
    adapter = app.app.url_map.bind("localhost")
    for key, item in by_id.items():
        assert adapter.match(item["endpoint"], method="POST")
        assert adapter.match(item["status"].replace("{job_id}", "job"), method="GET")
        assert adapter.match(item["result"].replace("{run_id}", "12"), method="GET")
        resolved = client.post("/api/fusion/chat", json={"text": f"/workflow {key}"})
        assert resolved.status_code == 200
        assert resolved.get_json()["workflow"] == item
    for item in catalogue["planned"]:
        assert "endpoint" not in item
        response = client.post("/api/fusion/chat", json={"text": "/workflow " + item["id"]})
        assert response.status_code == 409
        assert response.get_json()["status"] == "planned"
    assert client.post("/api/fusion/chat", json={"text": "/workflow typo"}).status_code == 404


def test_role_fields_match_original_post_validation(monkeypatch):
    monkeypatch.setattr(app, "_current_customer", lambda: {"id": "account-A", "email": "a@test"})
    client = app.app.test_client()
    specs = client.get("/api/workflows").get_json()["workflows"]
    for task in specs:
        fields = [f for f in task["fields"] if f["kind"] == "file" and f["required"]]
        if not fields or task["id"] == "import":
            continue
        response = client.post(task["endpoint"], data={})
        assert response.status_code == 400
        assert fields[0]["label"] in response.get_json()["error"]
