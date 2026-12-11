from shop.api.orders import create_order_handler


def test_create_order():
    create_order_handler({})
