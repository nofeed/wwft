import pytest

from wwft.companies import legal_forms, normalize_company
from wwft.packs import load_pack

FORMS = legal_forms([load_pack("it")])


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
    assert {normalize_company(name, FORMS) for name in names} == {expected}


def test_a_name_made_only_of_a_legal_form_is_kept():
    assert normalize_company("AG", FORMS) == "ag"


def test_different_companies_stay_different():
    assert normalize_company("Prima Assicurazioni S.p.A.", FORMS) != normalize_company("Prima Srl", FORMS)


def test_italian_legal_forms_come_from_the_pack():
    assert normalize_company("Esempio S.c.a.r.l.", FORMS) == "esempio"
    assert normalize_company("Esempio S.c.a.r.l.", legal_forms([])) == "esempio scarl"
