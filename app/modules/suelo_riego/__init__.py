from flask import Blueprint

suelo_riego_bp = Blueprint('suelo_riego', __name__)

from . import routes  # noqa: E402, F401
