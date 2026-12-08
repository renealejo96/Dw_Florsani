from flask import Blueprint

logistica_transporte_bp = Blueprint('logistica_transporte', __name__)

from app.modules.logistica_transporte import routes  # noqa: E402, F401
