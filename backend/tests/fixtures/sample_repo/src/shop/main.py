import shop.core.config
from shop.api import orders
from shop.api.orders import router as orders_router


def create_app():
    settings = shop.core.config.get_settings()
    orders.register(settings)
    return orders_router
