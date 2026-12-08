import audit_catalog


def test_package_exposes_version() -> None:
    assert audit_catalog.__version__ == "0.1.0"
