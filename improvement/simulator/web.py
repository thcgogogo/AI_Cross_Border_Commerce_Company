"""Local-only control plane. Results are derived from the log on every read."""
from pathlib import Path
import secrets
import threading

from flask import Flask, abort, jsonify, request, send_from_directory

from . import engine, scenarios
from .world import PROFILES, digest

ASSETS = Path(__file__).resolve().parents[1] / "dashboard"


def create_app(store, port):
    app = Flask(__name__, static_folder=None)
    token = secrets.token_urlsafe(32)
    guard = threading.Lock()
    workers = {}

    @app.before_request
    def local():
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if request.host not in hosts:
            abort(403)
        if request.method == "POST" and (
            not secrets.compare_digest(request.headers.get("X-Lab", ""), token)
            or request.headers.get("Origin") not in (None, "http://" + request.host)
        ):
            abort(403)

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers[
            "Content-Security-Policy"
        ] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.errorhandler(ValueError)
    def inconsistent(error):
        return jsonify(error=str(error), integrity="invalid", verdict="INCONCLUSIVE"), 409

    @app.errorhandler(KeyError)
    def missing(error):
        return jsonify(error="Missing evidence or unknown run"), 404

    @app.get("/")
    def home():
        return send_from_directory(ASSETS, "index.html")

    @app.get("/assets/<name>")
    def asset(name):
        return send_from_directory(ASSETS, name)

    @app.get("/api/runs")
    def index():
        cases = [flow for flow, _, _ in scenarios.catalogue()]
        suites = dict(full=len(cases), smoke=len(set(cases)), pilot=cases.count("settlement"))
        return jsonify(runs=store.index(), token=token, profiles=PROFILES, targets=scenarios.TARGETS,
                       suites=suites)

    @app.get("/api/runs/<key>")
    def report(key):
        return jsonify(engine.summary(store.read(key)))

    @app.get("/api/runs/<key>/evidence")
    def evidence(key):
        return jsonify(store.read(key))

    @app.get("/api/runs/<key>/case/<name>")
    def case(key, name):
        record = store.read(key)
        pair = next((p for p in record["pairs"] if p["id"] == name), None)
        if not pair:
            abort(404)
        return jsonify(pair)

    @app.get("/api/runs/<key>/company/<code>")
    def ledger(key, code):
        record = store.read(key)
        worlds, _ = scenarios.build(record["config"])
        world = worlds[code]
        if not any(x["hash"] == digest(world) for x in record["manifest"]["companies"]):
            raise ValueError("Historical company generator changed")
        return jsonify(world)

    @app.post("/api/runs")
    def launch():
        body = request.get_json()
        if not isinstance(body, dict):
            abort(400)
        replay = None
        if body.get("replay"):
            previous = store.read(body["replay"])
            body = previous["config"]
            replay = previous["manifest"]
            if replay is None:
                abort(400)
        required = {"mode", "profile", "scope", "seed"}
        optional = {"replicates", "min_confidence", "dataset", "max_latency_ratio",
                    "min_latency_delta_ms", "max_model_call_ratio", "max_token_ratio"}
        if (
            not required <= set(body) or not set(body) <= required | optional
            or body["profile"] not in ("all", *PROFILES)
            or body["scope"] not in ("full", "smoke", "pilot", *scenarios.CATALOGUE)
            or body["mode"] not in ("standard", "fusion")
            or type(body["seed"]) is not int
            or not 0 <= body["seed"] < 2**31
            or type(body.get("replicates", 1)) is not int
            or not 1 <= body.get("replicates", 1) <= 16
            or not isinstance(body.get("min_confidence", 0.0), (int, float))
            or isinstance(body.get("min_confidence", 0.0), bool)
            or not 0.0 <= float(body.get("min_confidence", 0.0)) <= 1.0
            or any(
                not isinstance(body.get(name, 0.0), (int, float))
                or isinstance(body.get(name, 0.0), bool)
                or float(body.get(name, 0.0)) < 0
                for name in ("max_latency_ratio", "min_latency_delta_ms",
                             "max_model_call_ratio", "max_token_ratio")
            )
            or ("dataset" in body and (
                not isinstance(body["dataset"], str) or not Path(body["dataset"]).is_file()))
        ):
            abort(400)
        with guard:
            if workers:
                return jsonify(error="A simulation is already active"), 409
            key = store.create(body)
            control = engine.Control()
            workers[key] = control

            def run():
                try:
                    engine.simulate(store, key, body, control, replay=replay)
                finally:
                    with guard:
                        del workers[key]

            threading.Thread(target=run, daemon=True).start()
        return jsonify(key=key), 202

    @app.post("/api/runs/<key>/<cmd>")
    def control(key, cmd):
        with guard:
            if key not in workers:
                abort(409)
            workers[key].change(cmd)
        return jsonify(accepted=True)

    return app
