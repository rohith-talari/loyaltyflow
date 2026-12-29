"""Standalone single-tenant LoyaltyFlow Salon Flask application factory."""
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix

from .cache import build_cache_client
from .celery_app import make_celery
from .config import Config
from .extensions import db, migrate
from .logging_utils import configure_logging
from .suspension import get_salon_identity, get_suspension_state

_SUSPENSION_EXEMPT_PREFIXES = (
    "/health",
    "/ready",
    "/internal/admin/",
    "/api/public/status",
    "/maintenance",
    "/static/",
)


def create_app(config_override: dict | None = None, *, redis_client=None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if config_override:
        app.config.update(config_override)
    if (
        str(app.config.get("SQLALCHEMY_DATABASE_URI", "")).startswith("sqlite")
        and not (config_override and "SQLALCHEMY_ENGINE_OPTIONS" in config_override)
    ):
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {}

    origins = list(app.config.get("FRONTEND_ORIGINS", []))
    if "*" in origins:
        raise ValueError("Wildcard '*' is forbidden in FRONTEND_ORIGINS")
    host_admin_origin = str(app.config.get("HOST_ADMIN_ORIGIN") or "").strip().rstrip("/")
    if host_admin_origin == "*":
        raise ValueError("Wildcard '*' is forbidden in HOST_ADMIN_ORIGIN")
    if host_admin_origin and host_admin_origin not in origins:
        origins.append(host_admin_origin)
    if not app.config.get("TESTING"):
        Config.validate_for_runtime(app.config)

    if app.config.get("TRUST_PROXY_COUNT", 0) > 0:
        count = int(app.config["TRUST_PROXY_COUNT"])
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=count, x_proto=count, x_host=count)

    configure_logging(app)
    db.init_app(app)
    migrate.init_app(app, db)

    from .db_rls import register_rls_hooks, verify_rls_db_role

    register_rls_hooks(app)
    if (
        app.config.get("ENFORCE_DB_RLS")
        and not app.config.get("TESTING")
        and not app.config.get("_MIGRATION_MODE")
    ):
        with app.app_context():
            verify_rls_db_role(db.engine)

    cors_resources: dict = {
        r"/api/*": {"origins": origins},
    }
    if host_admin_origin:
        cors_resources[r"/internal/admin/*"] = {
            "origins": [host_admin_origin],
            "allow_headers": [
                "Content-Type",
                "X-Admin-Secret",
                "X-Admin-Timestamp",
                "X-Admin-Nonce",
                "X-Request-Id",
            ],
            "methods": ["GET", "POST", "OPTIONS"],
        }

    CORS(
        app,
        resources=cors_resources,
        supports_credentials=True,
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-CSRF-Token",
            "Idempotency-Key",
            "X-Request-Id",
            "X-Salon-Session",
        ],
        expose_headers=[
            "X-Request-Id",
            "Retry-After",
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset",
        ],
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )

    if redis_client is not None:
        app.extensions["redis"] = redis_client
    else:
        app.extensions["redis"] = build_cache_client(app.config.get("REDIS_URL"))

    # Import models before registering blueprints / migrations.
    from . import models  # noqa: F401
    from .admin_bridge import admin_bridge
    from .auth import auth
    from .cli import cli_bp
    from .cron import cron
    from .customer_auth import customer_auth
    from .growth import growth
    from .menu import menu
    from .push_routes import push_bp
    from .referrals import referrals
    from .routes import api
    from .tracking import tracking

    app.register_blueprint(api)
    app.register_blueprint(growth)
    app.register_blueprint(auth)
    app.register_blueprint(referrals)
    app.register_blueprint(customer_auth)
    app.register_blueprint(menu)
    app.register_blueprint(push_bp)
    app.register_blueprint(tracking)
    app.register_blueprint(admin_bridge)
    app.register_blueprint(cli_bp)
    app.register_blueprint(cron)

    app.extensions["celery"] = make_celery(app)

    @app.before_request
    def _enforce_suspension():
        path = request.path or "/"
        if request.method == "OPTIONS":
            return None
        if any(path == p or path.startswith(p) for p in _SUSPENSION_EXEMPT_PREFIXES):
            return None
        if app.config.get("_MIGRATION_MODE"):
            return None
        state = get_suspension_state()
        if not state["suspended"]:
            return None
        identity = get_salon_identity()
        if path.startswith("/api/"):
            resp = jsonify(
                {
                    "error": state["reason"] or f"{identity['salon_name']} is temporarily unavailable for maintenance.",
                    "code": "salon_suspended",
                    "suspended": True,
                    "salon_name": identity["salon_name"],
                    "salon_slug": identity["salon_slug"],
                }
            )
            resp.status_code = 503
            resp.headers["Retry-After"] = "300"
            resp.headers["Cache-Control"] = "no-store, max-age=0"
            resp.headers["X-Maintenance-Mode"] = "1"
            return resp
        resp = app.make_response(
            (
                render_template(
                    "maintenance.html",
                    salon_name=identity["salon_name"],
                    reason=state["reason"],
                ),
                503,
            )
        )
        resp.headers["Retry-After"] = "300"
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        resp.headers["X-Maintenance-Mode"] = "1"
        return resp

    @app.get("/")
    def index():
        identity = get_salon_identity()
        state = get_suspension_state()
        return jsonify(
            {
                "service": "loyaltyflow-salon",
                "salon_name": identity["salon_name"],
                "salon_slug": identity["salon_slug"],
                "version": str(app.config.get("APP_VERSION") or "2.0.0"),
                "suspended": bool(state["suspended"]),
            }
        )

    @app.get("/maintenance")
    def maintenance():
        identity = get_salon_identity()
        state = get_suspension_state()
        return (
            render_template(
                "maintenance.html",
                salon_name=identity["salon_name"],
                reason=state["reason"] or "Scheduled maintenance in progress.",
            ),
            503 if state["suspended"] else 200,
        )

    @app.get("/api/public/status")
    def public_status():
        identity = get_salon_identity()
        state = get_suspension_state()
        return jsonify(
            {
                "salon_name": identity["salon_name"],
                "salon_slug": identity["salon_slug"],
                "suspended": bool(state["suspended"]),
                "reason": state["reason"],
                "version": str(app.config.get("APP_VERSION") or "2.0.0"),
            }
        )

    @app.get("/health")
    def health():
        identity = get_salon_identity()
        return jsonify(
            {
                "status": "ok",
                "salon_slug": identity["salon_slug"],
                "version": str(app.config.get("APP_VERSION") or "2.0.0"),
            }
        )

    @app.get("/ready")
    def ready():
        checks = {}
        ok = True
        try:
            db.session.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as exc:
            checks["database"] = f"error: {exc.__class__.__name__}"
            ok = False
        try:
            cache = app.extensions["redis"]
            cache.ping()
            checks["cache"] = "in_memory" if getattr(cache, "is_in_memory", False) else "redis"
        except Exception as exc:
            checks["cache"] = f"error: {exc.__class__.__name__}"
            ok = False
        return jsonify({"status": "ready" if ok else "degraded", "checks": checks}), (200 if ok else 503)

    @app.errorhandler(404)
    def handle_404(_err):
        return jsonify({"error": "Not found"}), 404

    @app.errorhandler(413)
    def handle_413(_err):
        return jsonify({"error": "Request body too large"}), 413

    @app.errorhandler(500)
    def handle_500(_err):
        db.session.rollback()
        app.logger.exception("unhandled_server_error")
        return jsonify({"error": "Internal server error"}), 500

    return app
