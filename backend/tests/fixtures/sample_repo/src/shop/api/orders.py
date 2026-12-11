import json

from ..core import config
from ..services.order_service import OrderService
from ..services.order_service import place_order as place
from . import helpers

router = object()


def register(settings):
    return settings


def create_order_handler(payload):
    data = helpers.parse(payload)
    config.get_settings()
    json.dumps(data)
    OrderService.validate(data)
    service = OrderService()
    service.create(data)
    return place(data)
