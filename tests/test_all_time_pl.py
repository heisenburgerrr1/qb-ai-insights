"""All-time Profit & Loss (v0.6.1): payroll dated far outside the recent years
(like the Enterprise Hockey School sample, where QuickBooks' All Transactions
P&L includes payroll that the 2040 months don't) must be found and included."""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.ai.tools import ToolError, run_tool
from app.main import create_app

from . import qbwc_sim as sim
from .test_qbwc_protocol import full_responder, make_settings, run_session


def old_payroll_responder(qbxml: str) -> str:
    """Trading in 2026; payroll only in March 2012 (outside the 10-year window)."""
    if "ProfitAndLossStandard" not in qbxml:
        return full_responder(qbxml)
    if "<ReportDateMacro>All<" in qbxml:
        return sim.sim_pl_accounts([("Program Fees", "2300.00")],
                                   [("Ice Rental", "1800.00"), ("Payroll Expenses", "317882.39")],
                                   [("Interest Income", "5.00")], "-317377.39")
    start = re.search(r"<FromReportDate>([\d-]+)<", qbxml).group(1)
    end = re.search(r"<ToReportDate>([\d-]+)<", qbxml).group(1)
    if start.endswith("-01-01") and end.endswith("-12-31"):          # a year or a decade
        if int(start[:4]) <= 2012 <= int(end[:4]):
            return sim.sim_payroll_pl("317882.39")
        if int(start[:4]) <= 2026 <= int(end[:4]):
            return sim.sim_pl("2300.00", "1800.00", "5.00", "505.00")
        return sim.SIM_PL_EMPTY
    return {"2012-03": sim.sim_payroll_pl("317882.39"),
            "2026-09": sim.sim_pl("1000.00", "800.00", "0.00", "200.00"),
            "2026-10": sim.sim_pl("1300.00", "1000.00", "5.00", "305.00")}.get(start[:7], sim.SIM_PL_EMPTY)


@pytest.fixture()
def old_payroll(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    sent: list[str] = []
    pct, closing = run_session(client, old_payroll_responder, sent)
    assert pct == 100 and "Problems" not in closing, closing
    return client, sent


def test_missing_years_are_found(old_payroll):
    client, sent = old_payroll
    db = client.app.state.db
    cf = db.companies()[0]["company_file"]
    assert "2012-03-01" in db.pl_periods(cf)
    periods = [re.search(r"<FromReportDate>([\d-]+)<.*<ToReportDate>([\d-]+)<", r).groups()
               for r in sent if "ProfitAndLossStandard" in r and "FromReportDate" in r]
    assert ("2010-01-01", "2016-12-31") in periods and ("2012-01-01", "2012-12-31") in periods
    # once 2012 explained the gap, the older decades were not searched
    assert ("2000-01-01", "2009-12-31") not in periods
    cov = run_tool(db, "get_data_coverage", {})
    assert cov["profit_and_loss_years_with_activity"] == ["2012", "2026"]
    assert cov["all_time_profit_and_loss_available"] is True


def test_all_time_lookup_matches_quickbooks(old_payroll):
    client, _ = old_payroll
    db = client.app.state.db
    r = run_tool(db, "get_profit_and_loss_all_time", {})
    t = r["totals_all_time"]
    assert (t["income"], t["expenses"], t["other_income"], t["net_income"]) == \
        ("2300.00", "319682.39", "5.00", "-317377.39")
    assert t["matches_quickbooks"] is True
    assert r["net_income_outside_monthly_detail"] == "0.00"
    assert r["years_with_monthly_detail"] == ["2012", "2026"]
    assert r["largest_accounts_all_time"][0]["account"] == "Payroll Expenses"
    # and the monthly lookup over the whole history gives the same net income
    pl = run_tool(db, "get_profit_and_loss", {"from_month": "2012-01", "to_month": "2026-12"})
    assert pl["totals_for_range"]["net_income"] == "-317377.39"
    # all-time report is downloadable too
    assert client.get("/export/report/profit_and_loss_all_time/all.csv").status_code == 200


def test_no_search_when_recent_years_explain_everything(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    sent: list[str] = []
    run_session(client, full_responder, sent)
    decade = [r for r in sent if "ProfitAndLossStandard" in r and "<FromReportDate>2000-01-01<" in r]
    assert decade == []
    r = run_tool(client.app.state.db, "get_profit_and_loss_all_time", {})
    assert r["totals_all_time"]["net_income"] == "5.00"


def test_all_time_report_rejected_is_partial_but_rest_continues(tmp_path):
    def responder(qbxml):
        if "<ReportDateMacro>All<" in qbxml:
            return sim._wrap('<GeneralSummaryReportQueryRs requestID="1" statusCode="3120" '
                             'statusSeverity="Error" statusMessage="SIMULATED: not supported"/>')
        return full_responder(qbxml)

    client = TestClient(create_app(make_settings(tmp_path)))
    pct, closing = run_session(client, responder)
    assert pct == 100 and "Profit & Loss" in closing
    db = client.app.state.db
    assert "2026-10-01" in db.pl_periods(db.companies()[0]["company_file"])
    with pytest.raises(ToolError) as e:
        run_tool(db, "get_profit_and_loss_all_time", {})
    assert "not been synced" in str(e.value)
