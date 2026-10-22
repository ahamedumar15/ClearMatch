"""Screening rules: name scoring, identifier comparison and the written decision rules."""
from pathlib import Path

import pytest

from clearmatch.matching import (
    compare_dob,
    compare_identifiers,
    compare_ids,
    expected_decision,
    has_hard_conflict,
    name_score,
    normalise_dob,
    verify_extraction,
)

ENTRY_DOB = "1971-08-22"


# ---------------------------------------------------------------- date of birth

@pytest.mark.parametrize("written", ["1971-08-22", "22/08/1971", "22-08-1971", "22.08.1971", "22 Aug 1971",
                                     "22 August 1971", "August 22, 1971", "1971-8-22", "1971/08/22"])
def test_dob_written_in_any_common_format_matches(written):
    assert compare_dob(written, ENTRY_DOB) == "match"
    assert compare_dob(ENTRY_DOB, written) == "match"


@pytest.mark.parametrize("garbled", ["??/??/19??", "22/08/19##", "unknown", "31/02/1971", "1971-13-01"])
def test_unreadable_dob_counts_as_missing_never_mismatch(garbled):
    # A mismatch can clear an alert; an unreadable date must send it to a human instead.
    assert compare_dob(garbled, ENTRY_DOB) == "missing"
    assert compare_dob(ENTRY_DOB, garbled) == "missing"


def test_blank_dob_is_missing():
    assert compare_dob("", ENTRY_DOB) == "missing"
    assert compare_dob(ENTRY_DOB, "") == "missing"


def test_day_and_month_swapped_is_partial():
    assert compare_dob("1971-03-02", "1971-02-03") == "partial"


def test_one_day_apart_is_partial():
    assert compare_dob("1971-08-21", ENTRY_DOB) == "partial"
    assert compare_dob("1971-08-23", ENTRY_DOB) == "partial"


def test_year_only_on_one_side_is_partial_when_years_agree():
    assert compare_dob("1971", ENTRY_DOB) == "partial"
    assert compare_dob(ENTRY_DOB, "1971") == "partial"


def test_year_only_with_a_different_year_is_mismatch():
    assert compare_dob("1980", ENTRY_DOB) == "mismatch"


def test_same_year_different_date_is_mismatch():
    # Planted case C00455 in the answer key: same birth year, clearly a different person.
    assert compare_dob("1971-03-02", ENTRY_DOB) == "mismatch"


def test_clearly_different_dob_is_mismatch():
    assert compare_dob("1988-04-17", ENTRY_DOB) == "mismatch"


def test_normalise_dob_returns_iso_or_year_or_blank():
    assert normalise_dob("22 Aug 1971") == "1971-08-22"
    assert normalise_dob("1971") == "1971"
    assert normalise_dob("??/??/19??") == ""


# ---------------------------------------------------------------- identifiers

def test_passport_match_ignores_punctuation_and_labels():
    assert compare_ids({"passport_no": "N 447-1932", "nic": ""}, ["Passport no: N4471932"]) == "match"


def test_different_passport_is_mismatch():
    assert compare_ids({"passport_no": "R7720415", "nic": ""}, ["N4471932"]) == "mismatch"


def test_no_ids_on_either_side_is_missing():
    assert compare_ids({"passport_no": "", "nic": ""}, ["N4471932"]) == "missing"
    assert compare_ids({"passport_no": "N4471932", "nic": ""}, []) == "missing"


# ---------------------------------------------------------------- names

def test_transliteration_variants_score_as_the_same_name():
    assert name_score("Arkadi Volkanoff", "Arkady Volkanov") >= 95


def test_reversed_name_order_scores_high():
    assert name_score("Volkanov Arkadi", "Arkadi Volkanov") >= 95


def test_unrelated_names_score_low():
    assert name_score("Priya Nadarajah", "Arkadi Volkanov") < 50


# ---------------------------------------------------------------- decision rules

ENTRY = {"dob": ENTRY_DOB, "id_numbers": ["N4471932"], "nationality": "Russian Federation"}


def _customer(dob="", passport="", nationality=""):
    return {"dob": dob, "passport_no": passport, "nic": "", "nationality": nationality}


def test_dob_and_passport_match_recommends_freeze():
    cmp = compare_identifiers(_customer(ENTRY_DOB, "N4471932", "Russian"), ENTRY)
    assert expected_decision(cmp) == "RECOMMEND_FREEZE"


def test_dob_and_nationality_match_recommends_freeze():
    cmp = compare_identifiers(_customer("22/08/1971", "", "Russian"), ENTRY)
    assert expected_decision(cmp) == "RECOMMEND_FREEZE"


def test_clear_dob_and_passport_conflict_clears():
    cmp = compare_identifiers(_customer("1988-04-17", "R7720415", "Russian"), ENTRY)
    assert expected_decision(cmp) == "CLEAR"


def test_missing_identifiers_escalate():
    cmp = compare_identifiers(_customer("", "", "Russian"), ENTRY)
    assert expected_decision(cmp) == "ESCALATE"


def test_dob_match_with_new_passport_escalates_not_clears():
    cmp = compare_identifiers(_customer(ENTRY_DOB, "R0000001", ""), ENTRY)
    assert not has_hard_conflict(cmp)
    assert expected_decision(cmp) == "ESCALATE"


def test_near_dob_escalates_even_with_a_passport_conflict_absent():
    cmp = compare_identifiers(_customer("1971-08-21", "", "Russian"), ENTRY)
    assert expected_decision(cmp) == "ESCALATE"


def test_dob_in_another_format_never_clears_the_designated_person():
    # The regression this file exists for: format differences used to read as a DOB mismatch, then CLEAR.
    cmp = compare_identifiers(_customer(ENTRY_DOB, "", "Russian"), {**ENTRY, "dob": "22 Aug 1971"})
    assert expected_decision(cmp) == "RECOMMEND_FREEZE"


# ---------------------------------------------------------------- extraction check against the notice

NOTICE = (Path(__file__).resolve().parent.parent / "data" / "notices" / "fiu_2026_014_volkanov.txt").read_text(
    encoding="utf-8")
EXTRACTED = {"primary_name": "Arkadi Petrovich VOLKANOV",
             "aliases": ["Arkady Volkanov", "Arkadi Volkanoff", "A. P. Volkanov"],
             "dob": "1971-08-22", "nationality": "Russian Federation", "id_numbers": ["N4471932"],
             "reference": "SYN-PF-2026-014"}


def test_a_faithful_extraction_is_verified():
    assert verify_extraction(EXTRACTED, NOTICE) == []


def test_a_misread_dob_is_not_verified():
    # One day out: the true match would then show a DOB conflict and could be cleared.
    assert verify_extraction({**EXTRACTED, "dob": "1971-08-23"}, NOTICE) == ["dob"]


def test_a_dob_given_only_as_a_year_is_verified_when_the_year_is_in_the_notice():
    assert verify_extraction({**EXTRACTED, "dob": "1971"}, NOTICE) == []


def test_a_misread_id_number_is_not_verified():
    assert verify_extraction({**EXTRACTED, "id_numbers": ["N4471982"]}, NOTICE) == ["id_numbers"]


def test_a_name_not_in_the_notice_is_not_verified():
    assert verify_extraction({**EXTRACTED, "primary_name": "Arkadi Petrovich VOLKOV"}, NOTICE) == ["primary_name"]


def test_an_invented_alias_is_not_verified():
    assert verify_extraction({**EXTRACTED, "aliases": ["Arkadi Volkanoff", "Pyotr Volkanov"]}, NOTICE) == ["aliases"]


def test_a_misread_reference_is_not_verified():
    assert verify_extraction({**EXTRACTED, "reference": "SYN-PF-2026-041"}, NOTICE) == ["reference"]


def test_blank_fields_are_not_flagged():
    # Missing values are already safe: a blank DOB or ID can only escalate, never clear.
    assert verify_extraction({**EXTRACTED, "dob": "", "id_numbers": [], "aliases": []}, NOTICE) == []
