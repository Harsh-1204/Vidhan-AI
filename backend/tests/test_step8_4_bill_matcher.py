"""Regression tests for Step 8.4 bill_matcher ordinal & subtitle normalization."""
from datetime import datetime
from types import SimpleNamespace

from services.bill_matcher import (
    match_external_bill,
    normalize_title_for_matching,
    normalize_written_ordinals,
)


def _bill(
    id_,
    title,
    *,
    bill_id=None,
    bill_number=None,
    bill_year=None,
    house=None,
    introduction_date=None,
    url=None,
    official_source_url=None,
):
    return SimpleNamespace(
        id=id_,
        bill_id=bill_id or f"bill-{id_}",
        title=title,
        bill_number=bill_number,
        bill_year=bill_year,
        house=house,
        introduction_date=introduction_date,
        url=url,
        official_source_url=official_source_url,
    )


def test_written_ordinal_normalization():
    assert normalize_written_ordinals("One Hundred and Thirtieth Amendment") == "130th Amendment"
    assert normalize_written_ordinals("Twenty-First Amendment") == "21st Amendment"
    assert normalize_written_ordinals("Second Amendment") == "2nd Amendment"
    assert normalize_written_ordinals("One Hundredth Amendment") == "100th Amendment"
    assert normalize_written_ordinals("Third Amendment") == "3rd Amendment"


def test_constitution_130th_matches_numeric_and_editorial_subtitle():
    local = [
        _bill(
            50,
            "The Constitution (130th Amendment) Bill, 2025 [Removal of Ministers upon Detention]",
            introduction_date=datetime(2025, 8, 20),
            url="https://prsindia.org/billtrack/the-constitution-one-hundred-and-thirtieth-amendment-bill-2025",
        )
    ]
    ext = {
        "title": "THE CONSTITUTION (ONE HUNDRED AND THIRTIETH AMENDMENT) BILL, 2025",
        "bill_number": "111",
        "bill_year": 2025,
        "house": "Lok Sabha",
        "introduction_date": datetime(2025, 8, 20),
        "official_source_url": "https://sansad.in/getFile/BillsTexts/LSBillTexts/Asintroduced/130th%20eng820202532515PM.pdf?source=legislation",
    }
    assert normalize_title_for_matching(local[0].title) == normalize_title_for_matching(ext["title"])
    res = match_external_bill(ext, local)
    assert res["status"] == "matched"
    assert res["bill"].id == 50


def test_step8_1_ambiguous_case_1_vbg_ram_g_flagged_not_blindly_merged():
    local = [
        _bill(
            39,
            "The Viksit Bharat – Guarantee for Rozgar and Ajeevika Mission (Gramin) VB – G RAM G Bill, 2025",
            bill_year=2025,
        )
    ]
    ext = {
        "title": "The Viksit Bharat Guarantee for Rozgar and Ajeevika Mission (Gramin) Bill, 2025",
        "bill_number": "197",
        "bill_year": 2025,
        "house": "Lok Sabha",
    }
    res = match_external_bill(ext, local)
    assert res["status"] == "ambiguous"
    assert res["bill"].id == 39


def test_step8_1_ambiguous_case_2_nuclear_energy_missing_space():
    local = [
        _bill(
            42,
            "The Sustainable Harnessing and Advancementof Nuclear Energy for Transforming India Bill, 2025",
            bill_year=2025,
        )
    ]
    ext = {
        "title": "The Sustainable Harnessing and Advancement of Nuclear Energy for Transforming India Bill, 2025",
        "bill_number": "196",
        "bill_year": 2025,
        "house": "Lok Sabha",
    }
    res = match_external_bill(ext, local)
    assert res["status"] == "ambiguous"
    assert res["bill"].id == 42


def test_step8_1_ambiguous_case_3_manipur_gst_second_amendment():
    local = [
        _bill(
            44,
            "The Manipur Goods and Services Tax (SecondAmendment) Bill, 2025",
            bill_year=2025,
        )
    ]
    ext = {
        "title": "The Manipur Goods and Services Tax (2nd Amendment) Bill, 2025",
        "bill_number": "140",
        "bill_year": 2025,
        "house": "Lok Sabha",
    }
    res = match_external_bill(ext, local)
    assert res["status"] == "ambiguous"
    assert res["bill"].id == 44


def test_step8_1_ambiguous_case_4_ibc_year_mismatch_stays_ambiguous():
    local = [
        _bill(
            54,
            "The Insolvency and Bankruptcy Code (Amendment) Bill, 2025",
            bill_year=2025,
            introduction_date=datetime(2025, 8, 12),
        )
    ]
    ext = {
        "title": "The Insolvency and Bankruptcy Code (Amendment) Bill, 2025",
        "bill_number": "107",
        "bill_year": 2026,
        "house": "Lok Sabha",
        "introduction_date": datetime(2026, 2, 1),
    }
    res = match_external_bill(ext, local)
    assert res["status"] == "ambiguous"
    assert res["match_method"] in ("title_year_conflict", "title_date_conflict")


def test_step8_1_ambiguous_case_5_income_tax_date_mismatch_stays_ambiguous():
    local = [
        _bill(
            55,
            "The Income-tax Bill, 2025",
            bill_year=2025,
            introduction_date=datetime(2025, 8, 11),
        )
    ]
    ext = {
        "title": "The Income-tax Bill, 2025",
        "bill_number": "104",
        "bill_year": 2025,
        "house": "Lok Sabha",
        "introduction_date": datetime(2025, 2, 13),
    }
    res = match_external_bill(ext, local)
    assert res["status"] == "ambiguous"
    assert res["match_method"] == "title_date_conflict"


def test_distinct_official_bills_never_merged_by_title_similarity():
    local = [
        _bill(
            116,
            "THE APPROPRIATION (No. 2) BILL, 2025",
            bill_number="35",
            bill_year=2025,
            house="Lok Sabha",
        )
    ]
    ext = {
        "title": "THE APPROPRIATION (No. 3) BILL, 2025",
        "bill_number": "36",
        "bill_year": 2025,
        "house": "Lok Sabha",
    }
    res = match_external_bill(ext, local)
    assert res["status"] == "new_bill"
    assert res["bill"] is None


def test_different_bill_titles_with_different_ordinals_do_not_match():
    a = normalize_title_for_matching("The Constitution (One Hundred and Thirtieth Amendment) Bill, 2025")
    b = normalize_title_for_matching("The Constitution (One Hundred and Twenty-Ninth Amendment) Bill, 2025")
    assert a != b
    assert "130th" in a
    assert "129th" in b
