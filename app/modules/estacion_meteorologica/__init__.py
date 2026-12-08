from flask import Blueprint

estacion_meteorologica_bp = Blueprint('estacion_meteorologica', __name__)

from . import routes  # noqa: E402, F401
