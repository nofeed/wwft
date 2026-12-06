import pytest

from wwft.companies import normalize_company


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["catworkx S.r.l.", "Catworkx Srl", "CATWORKX SRL"], "catworkx"),
        (["Esempio Digitale S.p.A.", "Esempio Digitale SpA", "Esempio Digitale spa"], "esempio digitale"),
        (["Muster GmbH & Co. KG", "Muster GmbH"], "muster"),
        (["Acme, Inc.", "Acme Ltd", "ACME Limited"], "acme"),
        (["Sample S.L.", "Sample SA"], "sample"),
    ],
)
def test_legal_forms_are_ignored(names, expected):
    assert {normalize_company(name) for name in names} == {expected}


def test_a_name_made_only_of_a_legal_form_is_kept():
    assert normalize_company("AG") == "ag"


def test_different_companies_stay_different():
    assert normalize_company("Prima Assicurazioni S.p.A.") != normalize_company("Prima Srl")
