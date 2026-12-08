import orders_inventory


def test_package_exposes_version() -> None:
    assert orders_inventory.__version__ == "0.1.0"
