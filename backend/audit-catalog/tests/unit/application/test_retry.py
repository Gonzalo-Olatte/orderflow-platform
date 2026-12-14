import pytest

from audit_catalog.application.retry import RetryPolicy


def test_the_wait_doubles_up_to_its_maximum():
    policy = RetryPolicy(max_retries=5, first_delay=1, max_delay=6)
    assert policy.delays == (1, 2, 4, 6, 6)


@pytest.mark.parametrize(("done", "delay"), [(0, 1), (1, 2), (2, None), (3, None)])
def test_after_the_last_retry_there_is_no_wait(done, delay):
    assert RetryPolicy(max_retries=2, first_delay=1, max_delay=10).delay_after(done) == delay


def test_without_retries_the_first_failure_is_final():
    assert RetryPolicy(max_retries=0).delay_after(0) is None


def test_the_default_covers_a_twenty_five_minute_outage():
    assert sum(RetryPolicy().delays) == 1503
