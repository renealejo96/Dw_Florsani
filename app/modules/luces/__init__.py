from flask import Blueprint

luces_bp = Blueprint('luces', __name__)

from app.modules.luces import routes  # noqa: E402, F401
