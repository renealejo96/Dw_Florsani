from flask import Blueprint

gestion_horas_bp = Blueprint('gestion_horas', __name__)

from app.modules.gestion_horas import routes  # noqa: E402, F401
