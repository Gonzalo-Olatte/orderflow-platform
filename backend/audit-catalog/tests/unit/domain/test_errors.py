from audit_catalog.domain.errors import DomainError


def test_domain_errors_are_exceptions():
    assert issubclass(DomainError, Exception)
