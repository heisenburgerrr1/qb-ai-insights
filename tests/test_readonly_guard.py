"""The read-only guard must block anything that isn't an allowlisted query."""
from __future__ import annotations

import pytest

from app.qbwc.requests import (
    ReadOnlyViolation,
    assert_read_only,
    company_query,
    host_query,
    wrap_request_set,
)


def doc(body: str) -> str:
    return wrap_request_set("13.0", body)


def test_allowed_queries_pass():
    assert assert_read_only(doc(host_query() + company_query())) == ["HostQueryRq", "CompanyQueryRq"]


@pytest.mark.parametrize("body", [
    "<CustomerAddRq><CustomerAdd><Name>X</Name></CustomerAdd></CustomerAddRq>",
    "<InvoiceModRq/>",
    "<TxnDelRq><TxnDelType>Invoice</TxnDelType><TxnID>1</TxnID></TxnDelRq>",
    "<TxnVoidRq/>",
    "<PayrollItemWageQueryRq/>",   # a query, but not allowlisted
    "<FakeQueryRqAdd/>",           # name tricks
])
def test_writes_and_unlisted_requests_are_blocked(body):
    with pytest.raises(ReadOnlyViolation):
        assert_read_only(doc(body))


def test_mixed_batch_is_blocked():
    with pytest.raises(ReadOnlyViolation):
        assert_read_only(doc(host_query() + "<CustomerAddRq/>"))


def test_empty_and_malformed_are_blocked():
    with pytest.raises(ReadOnlyViolation):
        assert_read_only(doc(""))
    with pytest.raises(ReadOnlyViolation):
        assert_read_only("<QBXML><QBXMLMsgsRq>")


def test_bad_version_rejected():
    with pytest.raises(ValueError):
        wrap_request_set('13.0"?><x', host_query())
