import logging
import os
import secrets

from flask import Flask, g

from . import db
from .config import Config


def create_app(start_worker=True):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = Flask(__name__)
    app.secret_key = Config.SECRET_KEY or secrets.token_hex(32)

    if Config.WHATSAPP_PROVIDER == "cloud" and not Config.WA_APP_SECRET:
        logging.getLogger("app").warning("WA_APP_SECRET is not set: incoming webhooks will be rejected in cloud mode.")
    os.makedirs(os.path.dirname(os.path.abspath(Config.DB_PATH)), exist_ok=True)
    conn = db.connect()
    db.init_db(conn)
    conn.close()

    @app.before_request
    def _open():
        g.db = db.connect()

    @app.teardown_request
    def _close(_exc):
        c = g.pop("db", None)
        if c is not None:
            c.close()

    from .routes import bp
    app.register_blueprint(bp)

    if start_worker:
        from .agent import worker
        worker.start(run_scheduler=Config.RUN_SCHEDULER)
    return app
