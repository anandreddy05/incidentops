from shop.core.config import get_settings


class OrderService:
    def create(self, data):
        self.validate(data)
        self.audit(data)
        return persist(data)

    @staticmethod
    def validate(data):
        return bool(data)


def persist(data):
    get_settings()
    return data


def place_order(data):
    return OrderService().create(data)
