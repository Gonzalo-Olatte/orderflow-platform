import src


def test_package_exposes_version() -> None:
    assert src.__version__ == "0.1.0"
