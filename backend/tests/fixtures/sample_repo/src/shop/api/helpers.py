def parse(payload):
    return dict(payload)


def check(value):
    return value


def check(value):  # noqa: F811 - redefinition makes the name ambiguous
    return not value


def run_check(value):
    return check(value)
