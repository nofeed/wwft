import re
import time
from importlib import import_module

import pytest

from wwft.extract import remote
from wwft.extraction import DESCRIPTION_CHARS, clear_caches, employer, extract, listing_text
from wwft.extraction.employer import client_description, is_agency_post, same_client
from wwft.extraction.language import ad_language
from wwft.extraction.models import Contract, Extraction, Salary, Stated
from wwft.extraction.requirements import headings
from wwft.extraction.salary import parse_number
from wwft.extraction.vocabulary import negator_before
from wwft.skills import find_skills

JOB = {"title": "Senior Backend Developer", "company": None, "description": ""}


def run(description: str, title: str = "Engineer", company: str | None = None):
    job = {"title": title, "company": company, "description": description}
    found = extract(job)
    text = listing_text(job)
    assert all(quote in text for quote in found.quotes())  # never a value without its quote
    return found


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("RAL: €37,000 - €46,000", (37000, 46000, "EUR", "year", "employee_gross", True)),
        ("Salary: $50-$75 /hour", (50, 75, "USD", "hour", "hourly", False)),
        ("Fascia di RAL: 30.000 – 35.000 €", (30000, 35000, "EUR", "year", "employee_gross", True)),
        ("Jahreszielgehalt von bis zu 100.000 €", (None, 100000, "EUR", "year", None, False)),
        ("Compensation EUR 75,000–92,000 per year", (75000, 92000, "EUR", "year", None, False)),
        ("Tariffa 450 €/giorno", (450, 450, "EUR", "day", "day_rate", False)),
        ("RAL compresa tra €25.000 e €30.000", (25000, 30000, "EUR", "year", "employee_gross", True)),
        ("RAL € 45/55.000", (45000, 55000, "EUR", "year", "employee_gross", True)),
        ("inquadramento retributivo tra i 25/29.000€", (25000, 29000, "EUR", "year", None, False)),
        (
            "pacchetto retributivo commisurato all'esperienza (intorno ai 130.000,00 €)",
            (130000, 130000, "EUR", "year", None, False),
        ),
        ("Range retributivo: 23.000€ - 26.000€", (23000, 26000, "EUR", "year", None, False)),
        ("Retribuzione: € 1.600 netti al mese", (1600, 1600, "EUR", "month", "employee_net", False)),
        (
            "Range retributivo: € 22.000 –€ 25.000 lordi annui",
            (22000, 25000, "EUR", "year", "employee_gross", False),
        ),
    ],
)
def test_salary_forms(text, expected):
    pay = run(text).salary
    assert pay is not None
    assert (pay.min, pay.max, pay.currency, pay.period, pay.pay_basis, pay.ral) == expected


@pytest.mark.parametrize(
    "text",
    [
        "We raised €50 million in funding.",
        "Initial compensation is up to $0.06 per word.",
        "Coworking allowance: $200/month",
        "Ruby (5+ years, expert-level)",
    ],
)
def test_no_salary_where_none_is_stated(text):
    assert run(text).salary is None


def test_only_the_head_of_a_huge_description_is_read_and_the_title_is_kept():
    pay = "RAL 30.000 €"
    assert run(" " * (DESCRIPTION_CHARS - len(pay)) + pay).salary is not None
    found = run(" " * DESCRIPTION_CHARS + pay, "Senior Engineer")
    assert found.salary is None
    assert found.seniority_stated is not None


def test_a_raw_pay_field_without_a_unit_is_doubtful_and_the_ads_words_beat_it():
    raw = run("Company: X\nSalary: 28 - 36").salary
    assert raw and (raw.min, raw.max, raw.currency, raw.period, raw.doubtful) == (28, 36, None, None, True)
    words = run("RAL: €30.000 - €35.000\nSalary: 25 - 35").salary
    assert words and (words.min, words.max) == (30000, 35000)


@pytest.mark.parametrize(
    ("title", "level"),
    [("Senior Java Developer", "senior"), ("Junior Claims Handler", "junior"), ("Frontend Intern", "intern"),
     ("Lead Data Engineer", "lead"), ("Senior Accountant Lead", "senior"), ("Lead Generation Manager", None),
     ("Junior / Senior Developer", None), ("Director of Sales", "director"),
     ("Entry-Level Analyst", "entry"), ("Software Engineer, New Grad", "entry"),
     ("Head of Corporate Legal", "director"), ("Senior Director, Global HR Operations", "director"),
     ("VP, Global Head of Trust & Safety", "executive"), ("Chief Technology Officer", "executive"),
     ("Senior Sales Executive", "senior"), ("Account Executive", None), ("Operations Team Lead", None),
     ("Sales Development Representative - Stage", "intern"), ("Neolaureato in Ingegneria", "entry"),
     ("Prima Esperienza | Sala", "entry"), ("Quadro amministrativo", "manager"),
     ("Direttore Vendite Estero", "director"), ("Dirigente medico", "director"),
     ("CEO - Direttore Generale", "executive"), ("Vicedirettore ristorante", None),
     ("Junior Sales Neolaureato/a", None), ("New Graduate Program Analyst", "entry"),
     ("Vice-President, Finance", "executive"), ("Direttrice Generale", "executive"),
     ("Chief Executive Officer", "executive"), ("Chief Information Security Officer", "executive"),
     ("Chief Engineer", None), ("Chief Mate", None), ("Chief of Staff", None),
     ("Junior Account Director", None), ("Direttore Lavori Junior", "junior"),
     ("Intern, Office of the VP", None), ("Assistant to the VP of Sales", None),
     ("Executive Assistant to the Chief Executive Officer", None), ("Director's Assistant", None),
     ("Assistente del Direttore Generale", None), ("Segretaria del Direttore", None),
     ("Cablatore Quadro Elettrico", None), ("Stage Manager", None), ("Stage Technician", None),
     ("Stage (6 mesi) Marketing", "intern"), ("Stage - Marketing", "intern"), ("Stage | Marketing", "intern"),
     ("Pipeline Stage - Analyst", None), ("Shift Lead", None), ("Team Leader Customer Care", None),
     ("Vice Direttore", None), ("Direttore di cantiere", None), ("Offerta di Stage", "intern"),
     ("Posizione di Senior Developer", "senior"), ("Path to Senior Engineer", "senior"),
     ("Chief Executive", "executive"),
     ("New Grad Director", None), ("Stage – Marketing", "intern"), (" Stage - Marketing", "intern"),
     ("Director’s Assistant", None), ("PA to the Chief Operating Officer", None),
     ("Vice Direttore Generale", "executive"), ("Vicedirettore Generale", "executive"),
     ("Direttore Punto Vendita", None), ("Direttore di sala", None), ("Secretary to the Director", None),
     ("Senior Executive Assistant", "senior"), ("Assistente dell'Amministratore Delegato", None),
     ("Segretario Junior", "junior"), ("EA to CEO", None), ("Neolaureati in Economia", "entry"),
     ("Reporting to Head of Engineering - Senior Developer", "senior"),
     ("Senior Developer to the Director", "senior"), ("Contabile Senior a riporto di Direttore", "senior"),
     ("Impiegato Junior, riporta a Dirigente", "junior"), ("Junior Analyst for the Head of Sales", "junior"),
     ("Contabile Senior al Direttore", "senior"), ("Impiegata Senior alla Direttrice", "senior"),
     ("Analista Senior del Direttore", "senior"), ("Contabile Junior della Direttrice", "junior"),
     ("Head of Sales", "director"), ("Direttore del personale", "director"),
     ("Impiegato alla Prima Esperienza", "entry"), ("Junior Customer Operations Assistant", "junior"),
     ("Executive Assistant", None), ("Assistant to the CEO", None),
     ("Impiegato anche prima esperienza", "junior"),
     ("Contabile Senior dell'Amministratore Delegato", "senior"),
     ("Impiegata Senior all'Amministratore Delegato", "senior"), ("Lead Assistant", None),
     ("Analyst to the Senior Partner", None), ("Developer for the Junior Team", "junior")],
)  # fmt: skip
def test_seniority_stated_is_a_level_word_in_the_title(title, level):
    found = run("", title).seniority_stated
    assert (found.value if found else None) == level


@pytest.mark.parametrize(
    ("text", "level"),
    [("You will report at C-level: senior executives are your audience.", None),
     ("You will report at C level: senior executives are your audience.", None),
     ("Communicate at a high level - senior stakeholders", None), ("Level: Senior", "senior"),
     ("Profile\n- Level: Junior", "junior"), ("Livello: quadro", "manager"),
     ("Seniority level: Director", "director"), ("1. Level: Senior", "senior"),
     ("Job Level: Senior", "senior"), ("Career level: Junior", "junior"),
     ("Experience level: Senior", "senior"),
     ("2) Level: Senior", "senior"), ("Livello di seniority: Senior", "senior"),
     ("Livello di esperienza: Junior", "junior")],
)  # fmt: skip
def test_a_level_label_opens_a_line(text, level):
    found = run(text).seniority_stated
    assert (found.value if found else None) == level


@pytest.mark.parametrize(("text", "level"), [("Level: Director", None), ("Livello: Senior", "senior")])
def test_an_assistants_level_label_states_only_its_own_grade(text, level):
    found = run(text, "Executive Assistant").seniority_stated
    assert (found.value if found else None) == level


@pytest.mark.parametrize(
    ("title", "description", "level"),
    [("Capo Turno Pressofusione", "", "lead"), ("Coordinatrice di sala", "", "lead"),
     ("Responsabile di Filiale", "", "manager"), ("Responsabile / Coordinatore", "", "manager"),
     ("Operations Team Lead", "", "lead"),
     ("Electrical Supervisor", "5+ years of experience in the field", "lead"),
     ("Addetto vendite", "Sarai responsabile di gestire il punto vendita.", None),
     ("Engineer", "Responsibilities\n- Mentor more junior engineers.", "senior"),
     ("Engineer", "Access to learning resources and mentorship.", None),
     ("Commerciale", "Valutiamo anche candidati alla prima esperienza.", "junior"),
     ("Trade Marketing Manager", "Una prima esperienza di gestione di un team.", None),
     ("Team Leader Customer Care", "", "lead"), ("Team-Lead Support", "", "lead"), ("Shift Lead", "", "lead"),
     ("Capi Reparto Montaggio", "", "lead"), ("Capo-reparto", "", "lead"),
     ("Supervisore di produzione", "", "lead"), ("Vice Direttore", "", "manager"),
     ("Vicedirettore", "", "manager"), ("Direttore Lavori", "", "manager"),
     ("Direttore Punto Vendita", "", "manager"), ("Direttore di sala", "", "manager"),
     ("Supervisora di reparto", "", "lead"),
     ("Commerciale", "Escluso chi è alla prima esperienza.", None),
     ("Commerciale", "Ricerca in esclusiva per profili alla prima esperienza.", "entry"),
     ("Consultant", "Stiamo cercando neolaureati in Economia.", "entry"),
     ("Consultant", "Cerchiamo un neolaureato in Economia.", "entry"),
     ("Commerciale", "Esclusi candidati alla prima esperienza.", None),
     ("Commerciale", "Non valutiamo chi è alla prima esperienza: richiesti 5 anni di esperienza.", "senior"),
     ("Engineer", "Our senior engineers mentor junior developers like you.", None),
     ("Engineer", "Responsibilities\n- Lead a team of 5 engineers", "lead"),
     ("Engineer", "Requirements\n- Experience as you manage a team of analysts", "lead"),
     ("Tecnico", "Il ruolo\n- Coordinando una squadra di 6 operatori", "lead"),
     ("Tecnico", "Il ruolo\n- Coordinare un team di tecnici", "lead"),
     ("Tecnico", "Requisiti\n- Capacità di guidare un team", "lead"),
     ("Tecnico", "Gestione di un team di 4 persone.", None),
     ("Engineer", "Benefits\n- Mentoring junior colleagues is part of our culture.", None)],
)  # fmt: skip
def test_role_words_and_duties_only_suggest_a_level(title, description, level):
    found = run(description, title)
    assert found.seniority_stated is None
    assert (found.seniority_inferred.value if found.seniority_inferred else None) == level


def test_wording_for_an_early_and_a_later_level_states_none_and_falls_back_to_years():
    text = "Requirements\n- 3+ years of experience\n- Mentor junior engineers\nAperto anche a neolaureati."
    found = run(text, "Senior Engineer")
    assert found.seniority_stated is None
    assert found.seniority_inferred and found.seniority_inferred.value == "mid"


def test_inferred_seniority_quotes_every_evidence_that_agrees():
    found = run("Requirements\n- 5+ years of experience in backend work\n- Mentor others").seniority_inferred
    assert found and found.value == "senior"
    assert found.quotes == ["Mentor others", "- 5+ years of experience in backend work"]
    in_title = run("", "Impiegato anche prima esperienza").seniority_inferred
    assert in_title and in_title.value == "junior"


@pytest.mark.parametrize(
    ("description", "level", "quote"),
    [("Il ruolo è aperto anche alla prima esperienza.", "junior", "anche alla prima esperienza"),
     ("Valutiamo anche neolaureati in Economia.", "junior", "anche neolaureati"),
     ("Aperto anche senza esperienza precedente.", "junior", "anche senza esperienza"),
     ("Aperto anche a neolaureati.", "junior", "anche a neolaureati"),
     ("Valutiamo anche candidati senza esperienza.", "junior", "anche candidati senza esperienza"),
     ("Cerchiamo candidati senza esperienza.", "entry", "senza esperienza"),
     ("Valutiamo anche due candidati alla prima esperienza.", "junior",
      "anche due candidati alla prima esperienza"),
     ("Valutiamo anche tre bravi candidati alla prima esperienza.", "entry", "alla prima esperienza"),
     ("Cerchiamo neolaureati, anche alla prima esperienza.", "entry", "neolaureati"),
     ("Aperto anche alla prima esperienza; ideale per neolaureati.", "entry", "neolaureati"),
     ("Valutiamo anche candidati senza esperienza. Cerchiamo neolaureati.", "entry", "neolaureati"),
     ("Cerchiamo un neolaureato in Economia.", "entry", "neolaureato"),
     ("Il ruolo è per chi è alla prima esperienza.", "entry", "alla prima esperienza")],
)  # fmt: skip
def test_first_timers_welcome_too_suggests_junior_not_entry(description, level, quote):
    found = run(description, "Commerciale").seniority_inferred
    assert found and (found.value, found.quotes) == (level, [quote])


@pytest.mark.parametrize(
    ("text", "years", "level"),
    [
        ("Minimum 2 years of dedicated claims handling experience", 2, "mid"),
        ("Almeno un anno di esperienza in un ruolo analogo", 1, "junior"),
        ("5+ years of experience in sales", 5, "senior"),
        ("Experience: 2–5 years in marketing", 2, None),
        ("3+ years of experience as a developer. 5+ years of experience as a lead.", None, None),
        ("5 years of experience is a plus", None, None),
        ("For over 20 years of experience we have grown", None, None),
    ],
)
def test_experience_years_and_the_level_they_imply(text, years, level):
    found = run(text)
    assert (found.min_experience_years.value if found.min_experience_years else None) == years
    assert (found.seniority_inferred.value if found.seniority_inferred else None) == level


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Permanent contract (full-time)", ["permanent"]),
        ("Tipo di contratto: Tempo determinato", ["fixed_term"]),
        ("This is a freelance, project-based role", ["freelance_vat"]),
        ("Contratto in partita IVA", ["freelance_vat"]),
        ("Stage extracurriculare di 6 mesi", ["internship"]),
        ("Permanent or fixed-term contract", []),
        ("Teilzeit oder Freelance", []),
        ("Our B2B customers love us", []),
    ],
)
def test_contract_type_needs_one_unambiguous_wording(text, kind):
    assert [found.value for found in run(text).contract_type] == kind


def test_ad_language():
    ads = {
        "EN": "We are looking for a developer to join our team. You will work with the team on your skills. ",
        "IT": "Cerchiamo uno sviluppatore che si unisca al nostro team. Con la tua esperienza di sviluppo e "
        "le competenze. ",
        "DE": "Wir suchen einen Entwickler für unser Team. Du bist mit der Arbeit vertraut und hast "
        "Erfahrung. ",
    }
    for value, ad in ads.items():
        found = run(ad * 2).ad_language
        assert found and found.value == value
    assert run("Hi").ad_language is None


def test_employer_and_agency():
    own = run("We build things.", company="Acme")
    assert own.employer and own.employer.value == "Acme" and own.agency_name is None
    agency = run("Randstad seleziona per conto di Intellico S.r.l. un DevOps.", company="Randstad Italia")
    assert agency.agency_name and agency.agency_name.value == "Randstad Italia"
    assert agency.employer and agency.employer.value.startswith("Intellico")
    unnamed = run("Per azienda cliente cerchiamo un contabile.", company="Adecco Italia")
    assert unnamed.employer is None and unnamed.agency_name


def test_spoken_languages_one_entry_per_language_with_the_marker_the_ad_states():
    found = run(
        "Fluency in English and Spanish, Portuguese is a plus. German C1 required, native speakers welcome."
    )
    marks = {s.language: (s.required, s.level) for s in found.spoken_languages}
    assert marks == {
        "English": ("unknown", None),
        "Spanish": ("unknown", None),
        "Portuguese": ("optional", None),
        "German": ("required", "C1"),
    }
    assert run("Italian: native speaker").spoken_languages[0].level == "C2"
    assert run("Find more English Speaking Jobs in Germany on Arbeitnow").spoken_languages == []
    assert run("We are an English-speaking team.").spoken_languages == []


def test_skills_are_marked_by_the_words_around_them():
    text = (
        "What you will do\nBuild services in Kafka.\nRequirements\n- Strong Python skills\n"
        "- Experience with cloud tools such as AWS or Azure\nNice to have\n- Rust\n"
    )
    found = {s.id: s.requirement for s in run(text).skills}
    assert found == {
        "kafka": "unknown",
        "python": "required",
        "aws": "example",
        "azure": "example",
        "rust": "desirable",
    }


def test_a_stack_in_a_developer_title_is_required_and_a_company_name_is_not():
    assert [s.id for s in run("", "Senior Java Developer").primary_stack] == ["java"]
    assert run("", "Developer - Java Cafe", company="Java Cafe").primary_stack == []
    assert run("", "Barista - Swift Cafe").primary_stack == []
    assert [s.id for s in run("Requirements: Golang and SQL").primary_stack] == ["go"]


def test_region_restriction():
    (found,) = run("You must be based in the EU to apply.").region_restrictions
    assert found.value == "must be based in the EU to apply"
    assert run("Remote across Europe").region_restrictions == []


@pytest.mark.parametrize(
    ("text", "bounds"),
    [
        ("Salary: 50-60k per year", (50000, 60000)),
        ("Salary: £40-50K a year", (40000, 50000)),
        ("salary range 50 to 60k per year", (50000, 60000)),
        ("Salary: €1.000,50 per month", (1000.5, 1000.5)),
        ("Salary: €1,000.50 per month", (1000.5, 1000.5)),
        ("Salary: 1 000 € al mese", (1000, 1000)),
        ("Salary: 1 000 000 € per year", (1000000, 1000000)),
        ("Gehalt: 4.500,00 € brutto/Monat", (4500, 4500)),
        ("Day rate: £450", (450, 450)),
        ("tariffa: €50/h", (50, 50)),
        ("Salary: 12,5 €/h", (12.5, 12.5)),
    ],
)
def test_amounts_read_to_the_right_magnitude(text, bounds):
    pay = run(text).salary
    assert pay is not None
    assert (pay.min, pay.max) == bounds


@pytest.mark.parametrize(
    ("text", "period"),
    [("Day rate: £450", "day"), ("tariffa: €50/h", "hour"), ("Salary: 12,5 €/h", "hour")],
)
def test_a_rate_names_its_period(text, period):
    assert run(text).salary.period == period


@pytest.mark.parametrize(
    "text", ["Salary: 50k-60 per year", "Salary: 500-60k per year", "Salary: 0 € per year"]
)
def test_an_unsure_amount_is_unknown_never_a_wrong_magnitude(text):
    assert run(text).salary is None


@pytest.mark.parametrize(
    ("description", "company"),
    [
        ("You will act on behalf of our shareholders.", "Acme Corp"),
        ("Lavoro per conto proprio non previsto", "Acme Spa"),
        ("Hiring on behalf of the Board", "Spotify"),
        ("Build things", "Talent Garden"),
        ("Build things", "Agenzia delle Entrate"),
        ("We are the Talent team", "Acme Corp"),
    ],
)
def test_a_direct_employer_is_not_an_agency(description, company):
    found = run(description, company=company)
    assert found.agency_name is None
    assert found.employer and found.employer.value == company


@pytest.mark.parametrize(
    ("description", "company"),
    [
        ("Our client is a leader in fintech.", "Foo"),
        ("Per conto di un nostro cliente cerchiamo uno sviluppatore.", "Foo"),
        ("We recruit on behalf of our clients.", "Foo"),
        ("Build things", "Bar Recruitment"),
        ("Build things", "Hays"),
    ],
)
def test_an_agency_cue_flags_the_post(description, company):
    assert run(description, company=company).agency_name


def test_a_named_client_stays_on_its_line_and_accepts_a_capital_per_conto():
    found = run("Per conto di Acme Srl\nSviluppatore Python", company="Hays")
    assert found.employer and found.employer.value == "Acme Srl"


def test_a_blank_company_is_no_company():
    found = run("Python developer", company="  ")
    assert found.employer is None and found.agency_name is None


@pytest.mark.parametrize(
    "text",
    [
        "Our company has 10 years of experience in the market.",
        "About us: 10 years of experience in the market",
        "Requirements: Since 2015 we have 10 years of history",
        "About us\nWe have 10 years of experience building software.\nRequirements\n- Python",
        "Chi siamo\nHa 10 anni di esperienza sul mercato.",
    ],
)
def test_company_history_is_not_the_experience_asked_for(text):
    found = run(text)
    assert found.min_experience_years is None and found.seniority_inferred is None


def test_experience_asked_of_the_candidate_still_reads_after_an_about_part():
    found = run("About us\nWe have 10 years of history.\nRequirements\n- 3 years of experience with Python")
    assert found.min_experience_years and found.min_experience_years.value == 3


@pytest.mark.parametrize(
    ("title", "company", "level"),
    [
        ("Developer at Junior Achievement", "Junior Achievement", None),
        ("Nurse, Senior Living", "Senior Living", None),
        ("Senior Nurse, Senior Living", "Senior Living", "senior"),
        ("Stage Manager", None, None),
        ("Stage in marketing", None, "intern"),
    ],
)
def test_seniority_stated_ignores_the_company_name_and_stage_manager(title, company, level):
    found = run("", title, company).seniority_stated
    assert (found.value if found else None) == level


@pytest.mark.parametrize(
    "text",
    [
        "You do not need to be located in the EU.",
        "We are not open to candidates based in the US.",
        "Candidates need not be based in Italy.",
        "No need to be based in Germany.",
    ],
)
def test_a_negated_restriction_is_none(text):
    assert run(text).region_restrictions == []


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Applicants are required to be based in Berlin, Munich, or Porto.",
         "required to be based in Berlin, Munich, or Porto"),
        ("We're considering candidates located in Italy, Spain or UK",
         "considering candidates located in Italy, Spain or UK"),
        ("Positions available for Dutch-speaking applicants residing in the Netherlands.",
         "available for Dutch-speaking applicants residing in the Netherlands"),
        ("Join us!\nLocation: EU\n(Remote)", "Location: EU"),
        ("Location: EU\nYou must be based in Berlin.", "must be based in Berlin"),
        ("Location: Milan or London\nYou need the right to work in the UK",
         "Location: Milan or London; right to work in the UK"),
        ("Must be based in the U.S. to apply.", "Must be based in the U.S. to apply"),
        ("You must be based in France, the UK, or Italy.", "must be based in France, the UK, or Italy"),
        ("You must be a resident of Germany.", "must be a resident of Germany"),
        ("Only for candidates based in the US & LATAM", "Only for candidates based in the US & LATAM"),
        ("This role is open to candidates across Europe", "open to candidates across Europe"),
        ("Work from anywhere in the EU.", "anywhere in the EU"),
        ("Remote (EU)", "Remote (EU)"),
    ],
)  # fmt: skip
def test_more_wordings_of_where_you_must_live(text, value):
    assert "; ".join(found.value for found in run(text).region_restrictions) == value


@pytest.mark.parametrize(
    "text",
    ["Location: Fully remote", "For candidates located in California: see our privacy notice.",
     "Our office location: Berlin", "Location: Remote (company HQ in Berlin, Germany)",
     "Location: Remote. We are headquartered in New York.", "Location: 100% remote, office in Paris, France",
     "Work from anywhere in the EU up to 30 days a year", "You must be based in commuting distance"],
)  # fmt: skip
def test_wording_that_requires_no_place_to_live(text):
    assert run(text).region_restrictions == []


@pytest.mark.parametrize(
    "text",
    ["401(k) match (US only)", "Pay is available to applicants residing in New York upon request",
     "We will be considering applicants in California", "Candidates need the right to work in the UK"],
)  # fmt: skip
def test_wording_that_may_be_about_pay_or_a_visa_is_unsure(text):
    assert [found.confidence for found in run(text).region_restrictions] == [0.7]


def test_an_affirmed_restriction_still_reads():
    (found,) = run("You must be based in the EU. Not open to students.").region_restrictions
    assert found.value.startswith("must be based in the EU")


def test_a_language_naming_a_market_is_not_a_spoken_language():
    assert run("We sell to the Spanish speaking market.").spoken_languages == []
    found = run("Spanish speaking market. English fluency required.").spoken_languages
    assert [(s.language, s.required) for s in found] == [("English", "required")]


def test_two_languages_in_one_sentence_get_their_own_marker():
    found = run("English fluency is required but German knowledge is a plus.").spoken_languages
    assert {s.language: s.required for s in found} == {"English": "required", "German": "optional"}


@pytest.mark.parametrize(
    ("description", "level"),
    [
        ("Conoscenza scolastica della lingua inglese.", "A2"),
        ("Discreta conoscenza della lingua inglese.", "B1"),
        ("Buona conoscenza della lingua inglese.", "B2"),
        ("Ottima conoscenza della lingua inglese.", "C1"),
        ("Inglese fluente.", "C1"),
        ("Inglese madrelingua.", "C2"),
        ("Buona o ottima conoscenza della lingua inglese.", "B2"),
        ("Ottima conoscenza della lingua inglese (B2).", "B2"),
        ("Buone conoscenze della lingua inglese.", "B2"),
        ("Conoscenze scolastiche della lingua inglese.", "A2"),
        ("Inglese: buono.", "B2"),
        ("Ottimo inglese.", "C1"),
        ("Buon livello di inglese.", "B2"),
        ("Italian: native or C1.", "C1"),
    ],
)
def test_level_words_store_the_lowest_level_they_span(description, level):
    assert [s.level for s in run(description).spoken_languages] == [level]


def test_each_language_takes_the_level_of_its_own_clause():
    found = run("Livello Italiano: Madrelingua e Livello Inglese: B1.").spoken_languages
    assert {s.language: s.level for s in found} == {"Italian": "C2", "English": "B1"}
    found = run("Fluent in Italian (native level) and English (minimum B2 level).").spoken_languages
    assert {s.language: s.level for s in found} == {"Italian": "C2", "English": "B2"}


def test_a_negated_level_word_states_no_level_and_keeps_the_language_required():
    found = run("Inglese non madrelingua (livello B2) richiesto.").spoken_languages
    assert [(s.level, s.required) for s in found] == [("B2", "required")]
    assert [s.level for s in run("Conoscenza dell'inglese, anche non fluente.").spoken_languages] == [None]
    found = run("English C1 (not native) required.").spoken_languages
    assert [(s.level, s.required) for s in found] == [("C1", "required")]


def test_a_language_is_required_only_by_a_required_word_and_never_in_an_or_list():
    marks = {
        text: [(s.language, s.required) for s in run(text).spoken_languages]
        for text in (
            "Inglese o tedesco fluente.",
            "English or German knowledge required.",
            "Native or non-native English speakers welcome.",
            "Per importante cliente italiano ottimo sviluppatore Java.",
            "Fluent German required.",
        )
    }
    assert marks == {
        "Inglese o tedesco fluente.": [("English", "unknown"), ("German", "unknown")],
        "English or German knowledge required.": [("English", "unknown"), ("German", "unknown")],
        "Native or non-native English speakers welcome.": [("English", "unknown")],
        "Per importante cliente italiano ottimo sviluppatore Java.": [("Italian", "unknown")],
        "Fluent German required.": [("German", "required")],
    }


@pytest.mark.parametrize(
    "description",
    [
        "Un ottimo ambiente di lavoro con un team italiano.",
        "Ottima azienda italiana cerca sviluppatore Python.",
        "Primario gruppo italiano con ottime prospettive.",
        "Azienda italiana offre bonus annuale e buoni pasto.",
    ],
)
def test_a_level_word_not_about_a_language_makes_no_entry(description):
    assert run(description).spoken_languages == []


@pytest.mark.parametrize(
    "description",
    [
        "Buon senso e conoscenza della lingua inglese.",
        "Requisiti: ottime capacità relazionali e conoscenza dell'inglese.",
        "Buone doti comunicative e conoscenza dell'inglese.",
        "Discreta autonomia e inglese.",
    ],
)
def test_a_level_word_in_another_piece_states_no_level(description):
    assert [s.level for s in run(description).spoken_languages] in ([], [None])


def test_a_negation_makes_optional_only_the_language_of_its_clause():
    found = run("Fluent Italian is required and no relocation needed.").spoken_languages
    assert [(s.language, s.required) for s in found] == [("Italian", "required")]
    found = run("English required and Italian not necessary.").spoken_languages
    assert {s.language: s.required for s in found} == {"English": "required", "Italian": "optional"}


@pytest.mark.parametrize(
    "description",
    [
        "Italian is not required.",
        "No Italian needed.",
        "Knowledge of Italian is not necessary.",
        "Non è richiesta la conoscenza dell'italiano.",
        "Italian is not a requirement.",
        "L'italiano non è indispensabile.",
        "Non serve parlare italiano.",
        "Anche senza conoscenza dell'italiano.",
    ],
)
def test_a_language_the_ad_says_is_not_needed_is_optional(description):
    found = run(description).spoken_languages
    assert [(s.language, s.required) for s in found] == [("Italian", "optional")]


def test_liking_a_skill_is_not_an_example_of_it():
    kinds = {s.id: s.requirement for s in run("We like Python. Strong Java required.", "Chef").skills}
    assert kinds == {"python": "unknown", "java": "required"}
    assert run("Cloud tools like AWS", "Chef").skills[0].requirement == "example"


@pytest.mark.parametrize(
    "description",
    [
        "Our client is a leader in fintech.",
        "We recruit on behalf of our clients.",
        "Unsere Kunden suchen einen Entwickler.",
        "Im Auftrag von einem Kunden.",
        "Il nostro cliente cerca un contabile.",
        "Notre client recherche un comptable.",
        "Per conto di un nostro cliente cerchiamo.",
        "Importante azienda cliente cerca.",
        "Per un nostro cliente cerchiamo.",
        "We hire for one of our clients.",
        "Selezioniamo per conto di un nostro cliente un contabile.",
        "Per conto di un importante gruppo italiano ricerchiamo un Project Manager.",
        "PHP Developer Per cliente in ambito finanziario ricerchiamo 1 sviluppatore.",
    ],
)
def test_every_client_cue_flags_an_agency_post(description):
    assert run(description, company="Foo").agency_name


@pytest.mark.parametrize(
    ("text", "kind"),
    [("Salary: €2,500 net per month", "employee_net"), ("Stipendio 2.000 euro netto al mese", "employee_net"),
     ("Salary: €60,000 gross per year", "employee_gross")],
)  # fmt: skip
def test_pay_says_whether_it_is_net_or_gross(text, kind):
    assert run(text).salary.pay_basis == kind


def test_an_annual_sum_defaults_to_a_year_only_from_ten_thousand():
    assert run("Salary: €10,000").salary.period == "year"
    assert run("Salary: €9,999").salary.period is None


def test_a_range_given_high_to_low_is_read_low_to_high():
    pay = run("salary: 40000 - 30000 EUR").salary
    assert (pay.min, pay.max) == (30000, 40000)


def test_two_different_amounts_in_the_best_source_state_none_but_a_repeat_states_one():
    assert run("The salary is €50,000 per year. The pay is €60,000 per year.").salary is None
    repeated = run("The salary is €50,000 per year. The pay is €50,000 per year.").salary
    assert repeated and repeated.min == 50000


def test_core_alone_does_not_read_ral_as_pay(monkeypatch):
    assert run("RAL 30.000").salary is not None
    salary = import_module("wwft.extraction.salary")
    salary._patterns.cache_clear()
    try:
        monkeypatch.setattr(salary, "installed_packs", lambda: [])
        assert run("RAL 30.000").salary is None
    finally:
        monkeypatch.undo()
        salary._patterns.cache_clear()


def test_core_alone_does_not_read_italian_words(monkeypatch):
    italian = "Requisiti:\nOttima conoscenza dell'inglese, 3 anni di esperienza"
    with_pack = run(italian)
    assert with_pack.spoken_languages and with_pack.min_experience_years
    assert headings(italian) == [(0, "required")]
    clear_caches()
    try:
        monkeypatch.setattr(import_module("wwft.extraction.vocabulary"), "installed_packs", lambda: [])
        found = run(italian)
        assert not found.spoken_languages and found.min_experience_years is None
        assert headings(italian) == []
    finally:
        monkeypatch.undo()
        clear_caches()


def _employer_named(found):
    return found.agency_name is not None


@pytest.mark.parametrize(
    ("group", "description", "title", "company", "reads"),
    [
        ("agency_name_words", "We build.", "Engineer", "Agenzia per il Lavoro Rossi", _employer_named),
        ("agency_phrases", "Il nostro cliente è un'azienda leader.", "Engineer", "Rossi", _employer_named),
        ("agency_phrases", "Il nostro cliente ricerca un contabile.", "Engineer", "Rossi", _employer_named),
        (
            "contrast",
            "Inglese fluente ma tedesco gradito",
            "Engineer",
            None,
            lambda f: (
                {s.language: s.required for s in f.spoken_languages}
                == {"English": "unknown", "German": "optional"}
            ),
        ),
        (
            "contrast",
            "Inglese fluente mentre il tedesco è gradito",
            "Engineer",
            None,
            lambda f: (
                {s.language: s.required for s in f.spoken_languages}
                == {"English": "unknown", "German": "optional"}
            ),
        ),
        (
            "spoken headings",
            "Lingue: inglese",
            "Engineer",
            None,
            lambda f: f.spoken_languages[0].required == "required",
        ),
        (
            "company_age",
            "Vantiamo oltre 30 anni di esperienza.",
            "Engineer",
            None,
            lambda f: f.min_experience_years is None,
        ),
        (
            "company_history",
            "La nostra storia: 30 anni di esperienza.",
            "Engineer",
            None,
            lambda f: f.min_experience_years is None,
        ),
        ("level_labels", "Livello: Senior", "Engineer", None, lambda f: f.seniority_stated is not None),
        (
            "examples",
            "Conosci linguaggi come Python o Go.",
            "Engineer",
            None,
            lambda f: f.skills[0].requirement == "example",
        ),
        (
            "candidate_cues",
            "Hai lavorato con Python.",
            "Engineer",
            None,
            lambda f: f.skills[0].requirement == "required",
        ),
        (
            "candidate_cues",
            "Devi conoscere Python.",
            "Engineer",
            None,
            lambda f: f.skills[0].requirement == "required",
        ),
        (
            "title_roles",
            "Lavoro in team.",
            "Sviluppatrice Python",
            None,
            lambda f: [s.name for s in f.primary_stack] == ["Python"],
        ),
    ],
)
def test_each_italian_word_group_reads(group, description, title, company, reads):
    assert reads(run(description, title, company)), group


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Chi siamo\nUn'azienda.", "other"),
        ("Cosa offriamo\nBuoni pasto.", "other"),
        ("Il ruolo\nSviluppo.", "duties"),
        ("Requisiti\nPython.", "required"),
    ],
)
def test_italian_headings_mark_their_part(text, kind):
    assert headings(text) == [(0, kind)]


def test_the_resume_prefill_reads_italian_remote_wording():
    assert remote("Lavoro da remoto")


def test_parse_number_tells_thousands_from_decimals():
    assert [parse_number(n) for n in ("30.000", "30,000", "16,5", "16.50", "1.000,50", "1,000.50")] == [
        30000, 30000, 16.5, 16.5, 1000.5, 1000.5,
    ]  # fmt: skip


@pytest.mark.parametrize(
    "text", ["Remote, US only.", "Europe-only role", "Candidates must be based in Spain"]
)
def test_each_restriction_form_reads(text):
    assert run(text).region_restrictions


@pytest.mark.parametrize(
    "text",
    [
        "Non EU citizens must be based in Italy.",
        "Remote (non-US): must be located in Europe",
        "Non-negotiable: you must be based in Germany.",
    ],
)
def test_a_negator_naming_a_bloc_or_a_hyphenated_non_keeps_the_restriction(text):
    assert run(text).region_restrictions


def test_the_nearest_negator_decides_the_restriction():
    assert run("Non EU applicants: no need to be based in Italy.").region_restrictions == []


def test_a_stage_opening_the_title_is_quoted_without_the_space_before_it():
    found = run("", "Acme Stage - Marketing", "Acme").seniority_stated
    assert found and (found.value, found.quote) == ("intern", "Stage")


def test_years_in_the_duties_part_are_not_experience_asked():
    assert run("Il ruolo\n- Gestirai clienti con 10 anni di esperienza").min_experience_years is None


def test_the_pack_phrases_flag_an_agency_post(monkeypatch):
    words = employer._pack_words()._replace(phrases=re.compile("zzz"))
    monkeypatch.setattr(employer, "_pack_words", lambda: words)
    assert run("Build things, zzz.", company="Foo").agency_name


@pytest.mark.parametrize(
    ("description", "employer_name", "agency_name"),
    [("Entra nel nostro team: cerchiamo un recruiter.", "Adecco Italia", None),
     ("Per azienda cliente cerchiamo un contabile. Entra nel nostro team!", None, "Adecco Italia"),
     ("Cerchiamo un recruiter per la filiale.", None, "Adecco Italia")],
)  # fmt: skip
def test_an_agency_hiring_for_itself_is_the_employer_unless_a_client_is_cued(
    description, employer_name, agency_name
):
    found = run(description, company="Adecco Italia")
    assert (
        found.employer.value if found.employer else None,
        found.agency_name.value if found.agency_name else None,
    ) == (
        employer_name,
        agency_name,
    )


def test_a_direct_employer_saying_per_conto_di_is_not_an_agency():
    found = run("Lavoriamo per conto di enti pubblici e cerchiamo un contabile.", company="Acme Spa")
    assert found.agency_name is None and found.employer and found.employer.value == "Acme Spa"


def test_ad_language_needs_eight_hits_and_a_clear_lead():
    english = "the and of to in for with you our is are will have your be as on that this"
    italian = "il lo gli che una di per il lo gli"
    assert ad_language(" ".join(english.split()[:7])) is None
    assert ad_language(" ".join(english.split()[:8])).value == "EN"
    assert ad_language(" ".join(english.split()[:12] + italian.split())) is None
    assert ad_language(" ".join(english.split()[:13] + italian.split())).value == "EN"


@pytest.mark.parametrize(
    "text", ["Ready to spark your growth with us?", "A spark of creativity", "Spark joy"]
)
def test_the_word_spark_in_prose_is_not_the_skill(text):
    assert run(text, "Chef").skills == []


@pytest.mark.parametrize("text", ["Apache Spark", "PySpark jobs", "Spark SQL and Spark Streaming"])
def test_spark_named_with_its_tech_context_is_the_skill(text):
    assert "spark" in [s.id for s in run(text, "Chef").skills]


def test_a_title_makes_only_a_stack_skill_required():
    assert {s.id: s.requirement for s in run("", "Machine Learning Engineer in Python").skills} == {
        "machine_learning": "unknown",
        "python": "required",
    }
    assert {s.id: s.requirement for s in run("", "Python Barista").skills} == {"python": "unknown"}


@pytest.mark.parametrize(
    ("title", "description", "company", "stack"),
    [
        (
            "Backend Engineer",
            "Our team of Java experts builds a Java platform; you will use Java daily.",
            None,
            set(),
        ),
        ("Backend Engineer", "Requirements: you know Java. We offer: Kotlin pizza.", None, {"java"}),
        (
            "Backend Engineer",
            "The role: you will work with Java. Candidates must have strong Java skills.",
            None,
            {"java"},
        ),
        (
            "Backend Engineer",
            "We are a Java shop. Strong knowledge of Java required for the team lead.",
            None,
            set(),
        ),
        ("Backend Engineer", "Experience with Java is a must.", None, {"java"}),
        ("Backend Engineer", "you have experience with Java", None, {"java"}),
        (
            "Backend Engineer",
            "Requirements:\n- Experience with Docker\nResponsibilities:\n- Ship Java services",
            None,
            set(),
        ),
        ("Backend Engineer", "We love Go. You will use Java daily.", None, set()),
        ("Backend Engineer", "Requirements: PHP. Nice to have: Go", None, {"php"}),
        ("Backend Engineer", "Il tuo profilo: Java. Costituisce un plus: Go", None, {"java"}),
        ("Backend Engineer", "Preferred: Java\nRequired: Linux", None, set()),
        ("Backend Engineer", "Requirements:\n- Java\n- SQL\nNice to have:\n- Go", None, {"java"}),
        (
            "Senior Backend Engineer",
            "We offer: Java, Python and a nice office. Requirements: teamwork",
            None,
            set(),
        ),
        ("Backend Engineer", "Knowledge of Java and Python would be great.", None, set()),
        ("Marketing Developer Advocate", "Requirements: Python, JavaScript", None, {"python", "javascript"}),
        ("Office Manager", "Requirements: Java", None, set()),
        ("Engineer", "About us: we are the Ruby group. Requirements: Linux", None, set()),
        ("Developer", "Requirements: Linux", "Python Solutions Srl", set()),
    ],
)
def test_the_required_stack_follows_what_is_asked_of_the_candidate(title, description, company, stack):
    found = run(description, title, company)
    assert {s.id for s in found.primary_stack} == stack


def test_spark_in_a_skills_list_is_the_skill_for_a_resume_and_a_listing():
    from wwft.skills import find_skills

    assert "spark" in find_skills("Skills: Python, Spark, Hadoop")
    assert "spark" in [s.id for s in run("Skills: Python, Spark, Hadoop", "Chef").skills]
    assert "spark" in find_skills("Ready to spark your growth")  # the shared taxonomy keeps the bare alias


@pytest.mark.parametrize(
    ("description", "company"),
    [
        ("Offriamo assistenza per cliente h24.", "Acme"),
        ("Il nostro cliente ideale è chi cerca qualità.", "Acme"),
        ("Our client is the center of everything we do.", "Acme"),
        ("Build things", "Hays Travel Ltd"),
        ("Build things", "Clinica Umana Srl"),
        ("Build things", "Experis Academy"),
    ],
)
def test_a_client_word_or_a_brand_inside_a_name_is_not_an_agency(description, company):
    assert run(description, company=company).agency_name is None


@pytest.mark.parametrize(
    "company",
    ["Randstad Italia", "Hays", "Gi Group Holding S.p.A.", "Michael Page International", "Umana Spa"],
)
def test_a_listed_agency_by_its_name_is_an_agency(company):
    assert run("Build things", company=company).agency_name


@pytest.mark.parametrize(
    ("text", "kind"),
    [("RAL 30.000 € netti", "employee_net"), ("RAL 900/1.100 € netti mensili", "employee_net"),
     ("Senior .NET Developer\nSalary: €50,000 per year", None)],
)  # fmt: skip
def test_a_net_or_gross_word_beats_the_ral_default_and_net_is_a_word(text, kind):
    assert run(text).salary.pay_basis == kind


def test_pay_without_a_currency_is_doubtful():
    assert run("Salary: 50000 per year").salary.doubtful


def test_a_currency_pair_after_the_amount_leaves_the_currency_unknown():
    assert run("Salary: $120,000 CAD/USD per year").salary.currency is None


def test_an_annual_size_amount_is_a_year_with_a_currency_or_the_ral_term():
    assert run("Salary: 50000").salary.period is None
    assert run("RAL 35/50.000").salary.period == "year"


def test_a_branch_of_a_listed_agency_is_an_agency():
    assert run("Build things", company="Manpower Filiale di Milano").agency_name


@pytest.mark.parametrize("company", ["Ali Professional", "Ali Lavoro", "MCS"])
def test_the_seed_agency_boards_are_agencies(company):
    found = run("Cerchiamo un magazziniere.", company=company)
    assert found.agency_name and found.agency_name.value == company and found.employer is None


def test_ad_language_reads_the_description_not_the_title():
    title = "We are looking for a developer to join our team and you will work with the team on the skills"
    assert run("Hi", title=title).ad_language is None


@pytest.mark.parametrize(
    "text",
    ["Requisiti:\n- Età compresa tra i 25 e i 35 anni", "Requisiti:\n- apprendistato, under 29 anni",
     "Requirements:\n- at least 18 years old"],
)  # fmt: skip
def test_an_age_limit_is_not_experience(text):
    assert run(text).min_experience_years is None


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("Addetto magazzino", "Conoscenza SAP richiesta."),
        ("Account Executive", "You must sell to Java teams."),
    ],
)
def test_only_a_tech_role_has_a_primary_stack(title, description):
    assert run(description, title=title).primary_stack == []


@pytest.mark.parametrize(
    ("title", "level"),
    [("Middle Office Analyst", None), ("Sales Manager Middle East", None), ("Stage Technician", None),
     ("Stage curriculare Marketing", "intern"), ("Stagista Marketing", "intern")],
)  # fmt: skip
def test_middle_is_no_level_and_stage_is_intern_only_as_a_contract(title, level):
    found = run("", title).seniority_stated
    assert (found.value if found else None) == level


def test_the_company_line_is_only_for_the_employer():
    found = run("We build things.", company="Freelance.com")
    assert found.contract_type == []
    assert found.employer and found.employer.value == "Freelance.com"


def test_the_structured_pay_is_read_and_the_description_beats_it():
    job = {"title": "Chef", "company": None, "salary_min": 30000.0, "salary_max": 40000.0, "currency": "EUR"}
    job |= {"pay_period": "year"}
    found = extract(job | {"description": "Cook things."}).salary
    assert found and (found.min, found.max, found.currency, found.period) == (30000, 40000, "EUR", "year")
    assert found.quote in listing_text(job | {"description": "Cook things."})
    stated = extract(job | {"description": "RAL: €35.000"}).salary
    assert stated and (stated.min, stated.max) == (35000, 35000)


@pytest.mark.parametrize(
    ("fields", "bounds"),
    [({"salary_min": 30000.0}, (30000, None)), ({"salary_max": 12.5, "currency": "EUR"}, (None, 12.5))],
)
def test_one_sided_structured_pay_keeps_its_open_end(fields, bounds):
    job = {"title": "Chef", "company": None, "description": "Cook.", "pay_period": "year"}
    found = extract(job | fields).salary
    assert found and (found.min, found.max) == bounds


def test_a_board_name_with_a_tagline_gives_the_name_alone():
    found = run("Cerchiamo addetti vendita.", company="Pot-Pourrì | Fashion Home Lifestyle").employer
    assert found and found.value == "Pot-Pourrì"


@pytest.mark.parametrize(
    ("text", "kind"),
    [("Sede di lavoro: Grosseto. Retribuzione: 1.400 € netti al mese", "employee_net"),
     ("Sede: Grosseto - Stipendio 1.400 € al mese", None),
     ("Salary: €40,000 net. Gross margin targets apply", "employee_net"),
     ("Salary: €40,000 gross; the net depends on your tax code", "employee_gross"),
     ("Net of taxes is up to you. Salary €40,000 gross", "employee_gross"),
     ("net €3,000/month, gross more", "employee_net")],
)  # fmt: skip
def test_gross_is_a_word_and_the_basis_word_nearest_the_figure_wins(text, kind):
    assert run(text).salary.pay_basis == kind


@pytest.mark.parametrize(
    ("text", "skill"),
    [("Java­Script", "javascript"), ("Kuber-\nnetes", "kubernetes"), ("ＰＹＴＨＯＮ", "python")],
)
def test_find_skills_reads_soft_hyphens_line_break_hyphens_and_full_width(text, skill):
    assert set(find_skills(text)) == {skill}


def test_the_company_line_never_reaches_the_salary_reader():
    assert run("We cook.", company="RAL 30.000 Srl").salary is None


def test_a_title_in_an_it_family_without_a_role_word_is_a_tech_role():
    assert [s.id for s in run("Requisiti: Java", title="Sistemista").primary_stack] == ["java"]


@pytest.mark.parametrize(
    ("text", "kinds"),
    [("Contratto a tempo indeterminato. Collaborazione freelance.", ["permanent", "freelance_vat"]),
     ("Contratto a tempo determinato o indeterminato", ["fixed_term", "permanent"]),
     ("Tempo determinato/indeterminato", ["fixed_term", "permanent"]),
     ("Contratto a tempo indeterminato o di apprendistato.", ["permanent", "apprenticeship"]),
     ("Contratto da dipendente o P.IVA", ["employee", "freelance_vat"]),
     ("Partita IVA/Prestazione occasionale", ["freelance_vat", "collaboration"]),
     ("Contratto: lavoro a chiamata", ["on_call"]),
     ("Contratto stagionale da aprile a novembre", ["seasonal"]),
     ("In Partita IVA per una collaborazione a tempo determinato fino al 15 dicembre", ["freelance_vat"]),
     ("Contratto a tempo determinato o collaborazione a Partita IVA", ["fixed_term", "freelance_vat"]),
     ("Bitpanda's perks do not apply to our internships", [])],
)  # fmt: skip
def test_every_contract_type_an_ad_offers_is_a_value(text, kinds):
    assert [found.value for found in run(text).contract_type] == kinds


@pytest.mark.parametrize(
    ("text", "kinds"),
    [("RAL 30.000 €", ["employee"]),
     ("Assunzione diretta. RAL 30.000 €. Contratto a tempo indeterminato.", ["permanent"]),
     ("Inserimento iniziale in somministrazione; RAL 25.000 €", ["agency_temp"]),
     ("Inserimento diretto in azienda o in somministrazione. RAL 23.000 €", ["employee", "agency_temp"]),
     ("Seguirai le pratiche di assunzione del personale somministrato", []),
     ("Ali Lavoro, agenzia specializzata nella somministrazione di personale", [])],
)  # fmt: skip
def test_employee_stands_only_where_no_term_is_stated(text, kinds):
    assert [found.value for found in run(text).contract_type] == kinds


@pytest.mark.parametrize(
    ("text", "term"),
    [("Contratto in somministrazione a tempo indeterminato", "open_ended"), ("Staff leasing", "open_ended"),
     ("Somministrazione a tempo determinato di 3 mesi", "fixed"), ("Inserimento in somministrazione", None)],
)  # fmt: skip
def test_agency_work_keeps_the_term_its_words_state(text, term):
    (found,) = run(text).contract_type
    assert (found.value, found.agency_term) == ("agency_temp", term)


@pytest.mark.parametrize(
    ("text", "kinds", "quote"),
    [("Contratto a tempo determinato finalizzato all'assunzione a tempo indeterminato", ["fixed_term"],
      "finalizzato all'assunzione"),
     ("Tempo determinato con possibilità di trasformazione a tempo indeterminato", ["fixed_term"],
      "possibilità di trasformazione"),
     ("Stage di 6 mesi finalizzato all’inserimento in apprendistato", ["internship"],
      "finalizzato all’inserimento in"),
     ("Contratto a tempo indeterminato", ["permanent"], None),
     # A renewal is a conversion only with permanent wording after it in its clause.
     ("Tempo determinato di 3 mesi, rinnovo a tempo indeterminato", ["fixed_term"], "rinnovo"),
     ("Rinnovo del tempo determinato previsto", ["fixed_term"], None),
     ("Tempo indeterminato e rinnovo annuale del badge", ["permanent"], None),
     ("Rinnovo possibile. Tempo indeterminato dopo un anno", ["permanent"], None),
     ("Azienda in fase di rinnovo del parco macchine cerca operaio con contratto a tempo indeterminato.",
      ["permanent"], None),
     # A negated renewal is no conversion, and the permanent wording after it is no contract either.
     ("Contratto stagionale senza possibilità di rinnovo a tempo indeterminato.", ["seasonal"], None),
     ("Contratto stagionale, escluso il rinnovo a tempo indeterminato.", ["seasonal"], None)],
)  # fmt: skip
def test_a_conversion_is_its_own_field_not_a_second_contract(text, kinds, quote):
    found = run(text)
    assert [contract.value for contract in found.contract_type] == kinds
    assert (found.conversion_prospect.quote if found.conversion_prospect else None) == quote


@pytest.mark.parametrize(
    ("text", "time", "hours"),
    [("Contratto part time 20 ore settimanali", "part_time", 20),
     ("Orario: part time verticale", "part_time", None),
     ("Orario di lavoro: 40h settimanali, full time", "full_time", 40),
     ("Contratto full time 40 ore settimanali oppure part time 30 ore settimanali", None, None),
     ("Part-time, RAL full-time equivalent 18.500 €", "part_time", None),
     ("Da 20 a 30 ore settimanali", None, None),
     ("Teilzeit, 25 Stunden pro Woche", "part_time", 25),
     ("Disponibilità 90 ore settimanali", None, None),
     ("Non è richiesto un impegno Full Time", None, None)],
)  # fmt: skip
def test_working_time_and_weekly_hours(text, time, hours):
    found = run(text)
    assert (found.working_time.value if found.working_time else None) == time
    assert (found.hours_per_week.value if found.hours_per_week else None) == hours


def test_blanking_the_company_keeps_the_offsets_of_the_title():
    found = run("Python is nice to have", title="Data Engineer at Acmeworks", company="Acmeworks")
    assert [(s.id, s.requirement) for s in found.skills] == [("python", "desirable")]
    assert found.primary_stack == []


def test_the_c0b_fields_round_trip_and_give_their_quotes():
    def said(value, quote):
        return Stated(value=value, quote=quote, confidence=1)

    found = Extraction(
        salary=Salary(quote="RAL", confidence=1, pay_basis="employee_gross", pay_basis_assumed=True,
                      payments_per_year=said(14, "14 mensilità")),
        contract_type=[
            Contract(value="agency_temp", agency_term="fixed", quote="a termine", confidence=1),
            Contract(value="employee", quote="assunzione", confidence=1),
        ],
        seniority_stated=said("executive", "Chief"),
        working_time=said("part_time", "part time"),
        hours_per_week=said(20.0, "20 ore settimanali"),
        conversion_prospect=said(True, "finalità assuntiva"),
        reserved_category=said("l68_art1", "art. 1"),
        evergreen=said(True, "candidatura spontanea"),
        ccnl=said("Commercio", "CCNL Commercio"),
        ccnl_level=said("4°", "4° livello"),
        ccnl_category=said("impiegato", "impiegato"),
        practical=[said("driving_licence", "patente B")],
        certificates=[said("HACCP", "HACCP")],
        agency_signals=[said("authorisation_line", "Aut. Min.")],
    )  # fmt: skip
    assert Extraction.model_validate_json(found.model_dump_json()) == found
    assert found.contract_type[0].agency_term == "fixed"
    assert sorted(found.quotes()) == sorted([
        "RAL", "14 mensilità", "a termine", "assunzione", "Chief", "part time", "20 ore settimanali",
        "finalità assuntiva", "art. 1", "candidatura spontanea", "CCNL Commercio", "4° livello", "impiegato",
        "patente B", "HACCP", "Aut. Min.",
    ])  # fmt: skip


# The lane B review's examples (ruling B8): a client named after "on behalf of" or "per conto di" is the
# employer; words like "Our Client" or "Azienda Cliente" name no one.
@pytest.mark.parametrize(
    ("description", "company", "employer"),
    [
        (
            "We are recruiting on behalf of The Client Group, a leader in retail.",
            "Talentia Srl",
            "The Client Group",
        ),
        ("Hiring on behalf of Customer Labs, a SaaS firm.", "Talentia Srl", "Customer Labs"),
        ("Selezioniamo per conto di Il Sole 24 Ore un giornalista.", "Gi Group", "Il Sole 24 Ore"),
        ("Recruiting on behalf of Clients, a leading bank.", "Talentia Srl", None),
        ("Hiring on behalf of Our Customers in retail.", "Talentia Srl", None),
        (
            "We are recruiting on behalf of The Walt Disney Company.",
            "Gi Group",
            "The Walt Disney Company",
        ),
        ("Selezioniamo per conto di Azienda Cliente operante nel settore GDO.", "Gi Group", None),
        ("Recruiting on behalf of Our Client, a leading bank", "Talentia Srl", None),
        ("Per conto di IL NOSTRO CLIENTE cerchiamo", "Gi Group", None),
        ("On behalf of Client Partners Inc, we are hiring.", "Talentia Srl", "Client Partners Inc"),
        ("Per conto di Clienti Primari selezioniamo", "Gi Group", None),
        ("On behalf of CUSTOMER we hire", "Gi Group", None),
        (
            "Ali Professional, per conto di McDonald’s, seleziona nuovi talenti.",
            "Ali Professional",
            "McDonald’s",
        ),
        (
            "Ricerca per conto di Ceresio 7 Pools & Restaurant la figura di:",
            "Ali Professional",
            "Ceresio 7 Pools & Restaurant",
        ),
        ("Per conto di Acme S.r.l. cerchiamo un tecnico.", "Gi Group", "Acme S.r.l."),
        ("Per conto di Acme - Sede di Milano cerchiamo.", "Gi Group", "Acme"),
        ("Selezioniamo per conto di Acme. Cerchiamo un tecnico.", "Gi Group", "Acme"),
        ("Per conto di Acme Spa. Cerchiamo un tecnico.", "Gi Group", "Acme Spa"),
        ("Per conto di Primaria Azienda Italiana cerchiamo.", "Gi Group", None),
        ("Per conto di Importante Gruppo Industriale cerchiamo.", "Gi Group", None),
        ("Per conto di Multinazionale Leader cerchiamo.", "Gi Group", None),
    ],
)
def test_a_named_client_is_the_employer_and_a_client_word_is_not_a_name(description, company, employer):
    found = run(description, company=company)
    assert found.agency_name and found.agency_name.value == company
    assert (found.employer.value if found.employer else None) == employer


@pytest.mark.parametrize(
    ("description", "agency"),
    [
        ("For one of our clients, we are looking for a Java developer.", True),
        ("On behalf of our client, a leading bank, we are recruiting a developer.", True),
        ("Our client, a leading bank, is looking for a developer.", True),
        ("We are looking for a developer for our client in Milan.", True),
        ("On behalf of a client we seek a Java developer", True),
        ("We're hiring engineers to deliver projects for our clients across Europe.", False),
        ("We are looking for passionate people who love working for our customers.", False),
        ("Looking for a challenge? Join us and build software for our clients.", False),
        ("Hiring now! Build products for our customers.", False),
        ("We are a consultancy recruiting talent for the customer success team", False),
        ("We deliver projects on behalf of our clients.", False),
        ("You will work for one of our clients.", False),
        ("We are looking for a Client Success Manager.", False),
        ("We are hiring engineers who care for our client's success.", False),
    ],
)
def test_a_consultancy_serving_clients_is_not_an_agency_one_recruiting_for_them_is(description, agency):
    assert (run(description, company="Talentia Srl").agency_name is not None) == agency


@pytest.mark.parametrize(("gap", "agency"), [(239, True), (255, False)])
def test_a_recruiting_word_counts_only_within_250_characters_of_the_client_mention(gap, agency):
    # "hiring" ends 245 characters after the mention, or starts 255 after it.
    assert is_agency_post(f"On behalf of our client{' ' * gap}hiring", None) == agency


@pytest.mark.parametrize(("gap", "found"), [(232, {"vinicola"}), (250, set())])
def test_a_client_description_stops_250_characters_after_its_cue(gap, found):
    # "vinicola" ends 241 characters after the cue, or starts 251 after it.
    text = f"Per conto di una azienda cliente{' ' * gap}vinicola"
    assert client_description("Enologo", text, "MCS") == found


def test_what_an_agency_does_for_its_client_is_a_signal():
    text = "Ali Professional, società di ricerca e selezione. Contratto di somministrazione. Staff leasing."
    found = {signal.value: signal.quote for signal in run(text, company="Ali Professional").agency_signals}
    assert found == {
        "somministrazione": "Contratto di somministrazione",
        "ricerca_selezione": "ricerca e selezione",
        "staff_leasing": "Staff leasing",
    }


@pytest.mark.parametrize(
    ("description", "company"),
    [
        ("Svolgiamo attività di ricerca per conto di Ferrari nel settore automotive.", "Bottega Rossi"),
        ("We build apps on behalf of Enel for the energy market.", "Accenture"),
        ("You will search for defects on behalf of Airbus.", "Testing Lab Srl"),
        ("Somministrazione della terapia ai pazienti.", "Clinica Rossi"),
    ],
)
def test_a_named_client_or_a_service_word_alone_is_no_agency_post(description, company):
    found = run(description, company=company)
    assert found.agency_name is None and found.employer and found.employer.value == company
    assert not found.agency_signals


def test_a_client_description_is_what_follows_the_cue_without_the_agency_title_and_client_words():
    words = client_description(
        "Magazziniere",
        "Ali Professional ricerca, per conto di un'importante azienda cliente del settore alimentare di "
        "Lodi, un Magazziniere. Altro testo.",
        "Ali Professional",
    )
    assert words == {"settore", "alimentare", "lodi"}
    assert client_description("Magazziniere", "Cerchiamo un magazziniere.", "Acme") == frozenset()
    first_cue = "Il nostro cliente: azienda vinicola delle Langhe. Lavorerai per conto di Barolo Spa."
    assert client_description("Enologo", first_cue, "MCS") == {"vinicola", "langhe"}


@pytest.mark.parametrize(
    ("second", "same"),
    [
        ("Per conto di un'azienda cliente del settore alimentare di Lodi cerchiamo un Magazziniere.", True),
        ("Per conto di un'azienda cliente del settore metalmeccanico di Brescia cerchiamo.", False),
        ("Cerchiamo un magazziniere.", False),
        ("Per conto di azienda cliente del settore alimentare di Lodi ricerchiamo un Magazziniere.", True),
        ("Per conto di azienda cliente cerchiamo un magazziniere.", False),
    ],
)
def test_two_posts_are_for_the_same_client_when_their_descriptions_overlap(second, same):
    first = client_description(
        "Magazziniere", "Per conto di azienda cliente del settore alimentare di Lodi.", "Adecco"
    )
    assert same_client(first, client_description("Magazziniere", second, "Gi Group")) == same


@pytest.mark.parametrize(
    "text",
    [
        "Buoni pasto da 7€ al giorno",
        "Retribuzione: 13° e 14° mensilità",
        "Retribuzione ai sensi della L. 68/99",
        "Stipendio secondo il D.Lgs. 198/2006",
        "Welfare aziendale 1.000 € all'anno",
        "Retribuzione in linea con il CCNL",
    ],
)
def test_benefits_law_citations_and_payment_counts_are_not_pay(text):
    assert run(text).salary is None


@pytest.mark.parametrize(
    ("text", "bounds"),
    [
        ("RAL tra i 30.000 e i 35.000 €", (30000, 35000)),
        ("Premio di produzione annuale, RAL 30.000 €", (30000, 30000)),
        ("RAL fino a 39.000 €", (None, 39000)),
        ("Retribuzione annua lorda a partire da €48.000", (48000, None)),
        ("Retribuzione: Netto mensile compreso tra € 1.400 e € 1.600", (1400, 1600)),
    ],
)
def test_italian_pay_wording_reads_its_bounds(text, bounds):
    pay = run(text).salary
    assert pay and (pay.min, pay.max) == bounds


@pytest.mark.parametrize(
    ("text", "currency"),
    [("Salary: C$80,000 per year", "CAD"), ("Salary: A$90,000 per year", "AUD"), ("Salary: $90,000", "USD")],
)
def test_a_dollar_with_a_country_letter_is_not_usd(text, currency):
    assert run(text).salary.currency == currency


@pytest.mark.parametrize(
    ("text", "basis"),
    [
        ("Paga oraria di 6€ netti all'ora", "hourly"),
        ("Collaborazione in P.IVA, tariffa 300 €/giorno", "day_rate"),
        ("Collaborazione in partita IVA per 40.000 € annui", "freelance_fee"),
        ("Collaborazione in partita IVA, compenso 40.000 € annui", None),
        ("Tirocinio con rimborso spese di 600 € al mese", "stipend"),
        ("Dipendente o P.IVA: RAL 30.000 €", "employee_gross"),
    ],
)
def test_the_pay_basis_follows_the_rate_and_the_contract_words(text, basis):
    assert run(text).salary.pay_basis == basis


@pytest.mark.parametrize(
    ("description", "country", "basis"),
    [
        ("Salary: €30,000 a year", "IT", ("employee_gross", True)),
        ("Salary: €30,000 a year", None, (None, False)),
        ("Stipendio 1.400 € al mese", "IT", (None, False)),
        ("Salary: €30,000 net a year", "IT", ("employee_net", False)),
    ],
)
def test_an_annual_figure_without_a_basis_word_is_assumed_gross_in_italy_only(description, country, basis):
    pay = extract(
        {"title": "Engineer", "company": None, "description": description, "country": country}
    ).salary
    assert pay and (pay.pay_basis, pay.pay_basis_assumed) == basis


def test_the_payments_a_year_come_with_their_quote():
    pay = run("RAL 30.000 €, 13° e 14° mensilità").salary
    assert pay and pay.payments_per_year and pay.payments_per_year.value == 14
    assert pay.payments_per_year.quote == "13° e 14°"


def test_a_target_beside_the_fixed_pay_is_kept_apart():
    found = run("Vergütung: 39.000€ Fixgehalt plus Provision mit Zielgehalt von 64.000€ brutto/Jahr.")
    assert found.salary and (found.salary.min, found.salary.includes_variable) == (39000, False)
    assert found.target_pay and found.target_pay.min == 64000


def test_an_ad_stating_only_a_target_keeps_it_as_pay_that_includes_variable():
    found = run("Retribuzione: RAL + variabile 45.000 €")
    assert found.salary and (found.salary.min, found.salary.includes_variable) == (45000, True)
    assert found.target_pay is None


def test_a_ral_figure_without_a_currency_is_not_doubtful():
    pay = run("RAL indicativa: 35K").salary
    assert pay and (pay.min, pay.doubtful) == (35000, False)


def test_the_pay_field_the_ad_overrides_is_noted():
    job = {"title": "Chef", "company": None, "salary_min": 30000.0, "salary_max": 40000.0, "currency": "EUR"}
    job |= {"pay_period": "year"}
    found = extract(job | {"description": "RAL: €35.000"})
    assert found.salary and found.salary.field_disagrees == "30000 - 40000 EUR"
    assert found.salary.field_disagrees in listing_text(job | {"description": "RAL: €35.000"})
    same = extract(job | {"description": "RAL: €30.000 - €40.000"}).salary
    assert same and same.field_disagrees is None


def _pay(description: str, country: str | None = None, **job) -> Salary | None:
    return extract(
        {
            "title": "Engineer",
            "company": None,
            "description": description,
            "country": country,
            "pay_period": "year",
        }
        | job
    ).salary


@pytest.mark.parametrize(
    ("text", "period"),
    [
        ("Compenso 40 € ora", "hour"),
        ("Compenso 40 €/ora", "hour"),
        ("Paga di 9 € all'ora", "hour"),
        ("Stipendio 1.500 € orario flessibile", None),
        ("Stipendio 1.500 € e ora anche buoni pasto", None),
        ("RAL 30.000 € (ora full remote)", "year"),
        ("Stipendio 1.500 € netti; orari 9-18", None),
        ("Stipendio 2.000 €. Al mese, un buono libri", None),
        ("Abbonamento mensile ai mezzi, RAL 30.000 €", "year"),
        ("Rimborso mensile abbonamento; RAL 30.000 €", "year"),
        ("RAL 2.100 € lordi/mese", "month"),
    ],
)
def test_an_hour_word_counts_only_on_the_amount_and_a_period_only_in_its_clause(text, period):
    pay = run(text).salary
    assert pay and pay.period == period


@pytest.mark.parametrize(
    ("text", "country", "basis"),
    [
        ("Dipendente o P.IVA, retribuzione 30.000 € annui lordi", None, "employee_gross"),
        ("Freelance o dipendente: RAL 30.000 €", None, "employee_gross"),
        (
            "Compenso 2.000 € netti al mese. Inviare CV citando la P.IVA del vostro studio.",
            None,
            "employee_net",
        ),
        ("Si richiede partita IVA. 2.000 € al mese", None, "freelance_fee"),
        ("Si richiede partita IVA. Compenso 2.000 € al mese", None, None),
        ("Stipendio 30.000 € annui. Non si accettano freelance.", None, None),
        ("Stipendio 30.000 € annui. Non si accettano freelance.", "IT", "employee_gross"),
        ("30.000 € annui. Sede legale Milano - P.IVA 01234567890", "IT", "employee_gross"),
        ("30.000 € annui. Sede legale Milano - P.IVA: 01234567890", None, None),
    ],
)
def test_a_word_labelling_the_figure_beats_a_freelance_word_and_a_vat_number_is_none(text, country, basis):
    pay = _pay(text, country)
    assert pay and pay.pay_basis == basis


@pytest.mark.parametrize(
    ("text", "bounds"),
    [
        ("RAL 35 mila euro", (35000, 35000)),
        ("RAL 35mila", (35000, 35000)),
        ("RAL tra i 30 e i 35 mila", (30000, 35000)),
    ],
)
def test_mila_is_thousands(text, bounds):
    pay = run(text).salary
    assert pay and (pay.min, pay.max, pay.period, pay.doubtful) == (*bounds, "year", False)


def test_a_ral_under_a_thousand_with_no_period_stays_doubtful():
    pay = run("RAL 800").salary
    assert pay and pay.doubtful


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Welfare aziendale e RAL di 32.000 €", 32000),
        ("Buoni pasto e retribuzione 1.500 € al mese", 1500),
        ("RAL 30.000€ e 5.000€ di welfare", 30000),
        ("Rimborso spese chilometrico 0,30 €/km e RAL 30.000 €", 30000),
    ],
)
def test_a_pay_word_between_a_benefit_and_the_amount_makes_it_pay(text, amount):
    pay = run(text).salary
    assert pay and (pay.min, pay.max) == (amount, amount)


@pytest.mark.parametrize(
    ("title", "text", "basis"),
    [
        ("Stage Marketing", "Previsto rimborso spese mensile di 800€", None),
        ("Marketing", "Tirocinio di 6 mesi. Indennità di tirocinio di 800 € mensili", "stipend"),
        ("Marketing", "Rimborso spese 600 € al mese", None),
        ("Stage Marketing", "Rimborso spese incluso nella RAL di 20.000 €", "employee_gross"),
        ("Stage Marketing", "Rimborso spese per le trasferte. Compenso 800 € al mese", None),
    ],
)
def test_an_allowance_is_a_stipend_only_for_an_internship_and_never_beside_a_ral(title, text, basis):
    pay = run(text, title=title).salary
    assert pay and pay.pay_basis == basis


@pytest.mark.parametrize(
    ("title", "text", "basis"),
    [
        (
            "Marketing Intern",
            "Tirocinio formativo (stage) di 6 mesi.\n\nCompenso: Rimborso spese di €800-1000/mese",
            "stipend",
        ),
        ("Marketing", "Offriamo uno stage di 6 mesi.\n\nRAL 24.000 €", "employee_gross"),
        ("Marketing", "Contratto a tempo indeterminato.\n\nRimborso spese 300 € al mese", None),
        ("Marketing", "Tirocinio di 6 mesi.\n\n1.000 € al mese con partita IVA", "freelance_fee"),
        ("Marketing", "Tirocinio di 6 mesi.\n\nRetribuzione 25.000 € annui", "stipend"),
    ],
)
def test_pay_in_an_internship_ad_is_a_stipend_unless_its_clause_says_otherwise(title, text, basis):
    pay = run(text, title=title).salary
    assert pay and pay.pay_basis == basis


def test_a_payment_count_after_the_amount_drops_only_that_end():
    pay = run("RAL 30.000 € e 14 mensilità").salary
    assert pay and (pay.min, pay.max) == (30000, 30000)
    assert pay.payments_per_year and pay.payments_per_year.value == 14


def test_the_payment_count_is_the_highest_stated():
    pay = run("RAL 30.000 €, tredicesima e quattordicesima").salary
    assert pay and pay.payments_per_year and pay.payments_per_year.value == 14


@pytest.mark.parametrize("months", ["13a e 14a", "13ª e 14ª", "13° e 14°", "13esima e 14esima"])
def test_paired_thirteenth_and_fourteenth_make_fourteen_payments(months):
    pay = run(f"Netto mensile 1.400 €, con {months}").salary
    assert pay and pay.payments_per_year and pay.payments_per_year.value == 14


@pytest.mark.parametrize("address", ["Via Roma 14a", "Via Roma 13a e 14ab"])
def test_an_address_number_is_not_a_payment_count(address):
    pay = run(f"Netto mensile 1.400 €. Sede: {address}, Milano").salary
    assert pay and pay.payments_per_year is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Netto mensile: 1.500", (1500, "month", "employee_net")),
        ("1.500 netti al mese", (1500, "month", "employee_net")),
        ("Lordo annuo 30.000", (30000, "year", "employee_gross")),
        ("Retribuzione d'ingresso: 25.000 €", (25000, "year", None)),
        ("Fisso 1.400 € al mese", (1400, "month", None)),
    ],
)
def test_the_specs_context_words_mark_pay(text, expected):
    pay = run(text).salary
    assert pay and (pay.min, pay.period, pay.pay_basis) == expected


def test_ote_is_a_pay_word_and_a_target_word_reaches_only_its_clause():
    found = run("Base salary €40,000 per year, OTE €60,000")
    assert found.salary and (found.salary.min, found.salary.includes_variable) == (40000, False)
    assert found.target_pay and found.target_pay.min == 60000
    far = run(
        "OTE plans are reviewed every year for all members of our sales team and base salary is €40,000"
    )
    assert far.salary and far.salary.includes_variable is False


def test_a_bare_number_before_a_pay_word_is_not_pay():
    assert run("We are hiring 3 OTE based account executives").salary is None


@pytest.mark.parametrize(
    ("text", "basis"),
    [("Salary: $30,000 a year", (None, False)), ("Salary: €2,500 a month", (None, False))],
)
def test_the_assumed_convention_needs_its_currency_and_period(text, basis):
    pay = _pay(text, "IT")
    assert pay and (pay.pay_basis, pay.pay_basis_assumed) == basis


@pytest.mark.parametrize(
    ("description", "field"),
    [("RAL: €30.000 - €40.000", "USD"), ("Stipendio 30.000 - 40.000 € al mese", "EUR")],
)
def test_the_pay_field_disagrees_on_currency_or_period(description, field):
    pay = _pay(description, salary_min=30000.0, salary_max=40000.0, currency=field)
    assert pay and pay.field_disagrees == f"30000 - 40000 {field}"


def test_a_disagreeing_pay_field_is_quoted():
    job = {"title": "Chef", "company": None, "description": "RAL: €35.000", "salary_min": 30000.0}
    job |= {"pay_period": "year"}
    found = extract(job | {"salary_max": 40000.0, "currency": "EUR"})
    assert found.salary and found.salary.field_disagrees in found.quotes()


@pytest.mark.parametrize(
    "text",
    [
        "Salary: R$5.000 per month",
        "Salary: NZ$80,000 per year",
        "Gross margin €40,000 per year",
        "Margine di 40.000 € l'anno, RAL da definire",
    ],
)
def test_an_unknown_dollar_and_a_margin_are_not_pay(text):
    assert run(text).salary is None


def test_a_gross_margin_is_no_gross_word():
    pay = run("Salary: €40,000 - €50,000 per year. Gross margin 30%").salary
    assert pay and pay.pay_basis is None


@pytest.mark.parametrize(
    ("listings", "basis"),
    [
        ([{"scope": "it:remote"}], ("employee_gross", True)),
        ([{"scope": "remote"}], (None, False)),
        ([], (None, False)),
    ],
)
def test_a_job_without_a_country_follows_the_market_its_search_found_it_in(listings, basis):
    pay = _pay("Salary: €30,000 a year", listings=listings)
    assert pay and (pay.pay_basis, pay.pay_basis_assumed) == basis


@pytest.mark.parametrize(
    ("title", "text", "expected"),
    [
        (
            "Front office",
            "- RAL iniziale: €32.000\n- Buoni pasto da €10\n- Welfare €1.000 annui",
            (32000, 32000, "year"),
        ),
        (
            "Cuoco",
            "Retribuzione: Parametrata su una RAL base (14 mensilità) di circa € 29.400 (pari a circa €\n"
            "2.100 lordi/mese base). I ratei di 13ª e 14ª mensilità vengono liquidati mensilmente",
            (29400, 29400, "year"),
        ),
        ("Junior HR Specialist (stage)", "- Monthly Salary EUR 900.", (900, 900, "month")),
        (
            "HR",
            "apprendistato con retribuzione indicativa intorno a 1600€ netto/mese a inizio percorso "
            "(tredici mensilità)",
            (1600, 1600, "month"),
        ),
        (
            "Spa",
            "retribuzione lorda mensile pari a 1821,63 euro + 13, 14 e ROL liquidati mensilmente.",
            (1821.63, 1821.63, "month"),
        ),
        ("Pulizie", "- RAL pari a €12.810 (riparametrata sulle 21 ore settimanali);", (12810, 12810, "year")),
        ("Front office", "- Retribuzione indicativa: 13.000€ - 15.000€", (13000, 15000, "year")),
        ("Contabile", "Range Ral riparametrata al part-time 30 ore: 30k-32k", (30000, 32000, "year")),
        ("Stage Operations", "Previsto rimborso spese mensile di 800€", (800, 800, "month")),
        ("Stage Sales", "Previsto rimborso spese mensile di 600€", (600, 600, "month")),
    ],
)
def test_workable_ads_pay_sentences(title, text, expected):
    pay = run(text, title=title).salary
    assert pay and (pay.min, pay.max, pay.period) == expected


@pytest.mark.parametrize(
    "phrase",
    [
        "riparametrata al part time", "riparametrato sul part-time", "riparametrata sulle 21 ore",
        "riparametrata sulle 21,5 ore", "RAL part time", "RAL part-time", "rapportata al part time",
        "rapportato al part time",
    ],
)  # fmt: skip
def test_wording_that_marks_the_pay_as_part_time_pay(phrase):
    pay = run(f"Part time 20 ore. RAL 15.000 € lordi, {phrase}.").salary
    assert pay and pay.part_time_pay and pay.part_time_pay.quote == phrase
    negated = run(f"Part time 20 ore. RAL 30.000 € lordi, non {phrase}.").salary
    assert negated and negated.part_time_pay is None


@pytest.mark.parametrize(
    "phrase", ["riparametrata al full time", "riparametrata sul tempo pieno", "riparametrata sulle 40 ore"]
)
def test_pay_scaled_to_full_time_is_not_part_time_pay(phrase):
    pay = run(f"Part time 20 ore. RAL 30.000 € lordi, {phrase}.").salary
    assert pay and pay.part_time_pay is None


def test_parentheses_before_an_amount_read_in_linear_time():
    started = time.perf_counter()
    pay = run("RAL" + "( )" * 29 + "a 30.000 €").salary
    assert time.perf_counter() - started < 0.1 and pay is None


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Orario fisso 9-18. RAL 30.000 €", 30000),
        ("Orario fisso 9-18\nRetribuzione 1.500 € netti al mese", 1500),
        ("Telefono fisso 02 1234567. Stipendio 1.500 € al mese", 1500),
        ("Azienda con fatturato netto di 50.000.000 €. Retribuzione 1.500 € al mese", 1500),
        ("Gruppo con utile netto 2.000.000 € nel 2025.\nStipendio: 1.600 € netti", 1600),
        ("Offriamo RAL 30.000 €, premio di produzione lordo fino a 3.000 €", 30000),
        ("Welfare netto 1.000 €. RAL 30.000 €", 30000),
    ],
)
def test_a_gross_or_net_word_is_no_pay_word(text, amount):
    pay = run(text).salary
    assert pay and (pay.min, pay.max) == (amount, amount)


@pytest.mark.parametrize("text", ["Peso netto 25 kg", "Premio lordo 3.000 € annui", "Compenso 3 milioni"])
def test_a_weight_a_bonus_and_millions_are_not_pay(text):
    assert run(text).salary is None


def test_a_later_ral_is_not_the_pay():
    pay = run("- RAL iniziale: €32.000\n- RAL a regime dopo 4 anni: €34.000–35.000").salary
    assert pay and (pay.min, pay.max, pay.ral, pay.pay_basis) == (32000, 32000, True, "employee_gross")


def test_a_ral_takes_its_basis_from_its_own_sentence():
    pay = run("Welfare netto 1.000 €. RAL 30.000 €").salary
    assert pay and pay.pay_basis == "employee_gross"


@pytest.mark.parametrize(
    ("text", "period"),
    [
        ("Compenso 15 € orari", "hour"),
        ("Retribuzione 9 euro lordi orari", "hour"),
        ("Paga 10 euro l’ora", "hour"),
        ("Paga 10 euro all’ora", "hour"),
        ("Retribuzione 9 € / ora", "hour"),
        ("Stipendio 1.500 € ora disponibile", None),
        ("RAL 30.000 € l'ora di pranzo inclusa", "year"),
        ("Abbonamento mensile ai mezzi, stipendio 1.500 €", None),
        ("Retribuzione di 9.000 € (RAL part-time)", "year"),
        ("Stipendio 1.500 € per 13 mensilità", None),
    ],
)
def test_hour_words_a_ral_and_the_payment_count_after_the_amount(text, period):
    pay = run(text).salary
    assert pay and pay.period == period


def test_mila_is_a_whole_word():
    pay = run("RAL 35 milanesi").salary
    assert pay and pay.min == 35


@pytest.mark.parametrize(
    "text",
    [
        "Retribuzione riparametrata per 30 ore: 25",
        "RAL riparametrata sulle ore effettivamente lavorate dal candidato nel corso del primo anno: 30k",
    ],
)
def test_a_label_reaches_only_a_near_priced_amount(text):
    assert run(text).salary is None


def test_retribuzione_d_ingresso_leads_to_its_amount():
    pay = run("Retribuzione d'ingresso 25.000 €").salary
    assert pay and pay.min == 25000


@pytest.mark.parametrize(
    "footer",
    ["P.IVA IT01234567890", "P.IVA IT 01234567890", "P.IVA n. 01234567890", "P.IVA e C.F. 01234567890"],
)
def test_a_vat_number_in_its_usual_forms_is_no_freelance_word(footer):
    pay = run(f"30.000 € annui. {footer}").salary
    assert pay and pay.pay_basis is None


@pytest.mark.parametrize(
    ("text", "basis"),
    [
        ("Stage con rimborso spese di 300 € al mese", "stipend"),
        ("Startup early stage. Rimborso spese 300 € al mese", None),
    ],
)
def test_an_internship_word_marks_a_stipend_only_in_the_figures_clause(text, basis):
    pay = run(text, title="Stage Operations").salary
    assert pay and pay.pay_basis == basis


@pytest.mark.parametrize(
    ("job", "basis"),
    [
        ({"listings": [{"scope": "satispay"}, {"scope": "it"}]}, ("employee_gross", True)),
        ({"listings": [{"scope": "remote"}, {"scope": "it"}]}, ("employee_gross", True)),
        ({"listings": [{"scope": "satispay"}], "location": "Milano"}, ("employee_gross", True)),
        ({"listings": [{"scope": "satispay"}], "location": "Venice, CA"}, (None, False)),
    ],
)
def test_a_job_takes_its_market_from_a_market_scope_then_its_location(job, basis):
    pay = _pay("Salary: €30,000 a year", **job)
    assert pay and (pay.pay_basis, pay.pay_basis_assumed) == basis


def test_a_job_found_in_two_markets_takes_no_market_from_its_scopes(monkeypatch):
    salary = import_module("wwft.extraction.salary")
    (italy,) = salary.installed_packs()
    salary._patterns.cache_clear()
    try:
        monkeypatch.setattr(
            salary, "installed_packs", lambda: [italy, italy.model_copy(update={"country": "DE"})]
        )
        pay = _pay("Salary: €30,000 a year", listings=[{"scope": "it"}, {"scope": "de"}])
        assert pay and pay.pay_basis is None
    finally:
        monkeypatch.undo()
        salary._patterns.cache_clear()


def test_a_bonus_named_gross_stays_a_bonus():
    assert run("Premio lordo annuo 3.000 €").salary is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Stipendio netto ca. 22.000 € annui", (22000, "employee_net")),
        ("Fisso 1.200 € + provvigioni", (1200, None)),
        ("Netto: 1.500 €", (1500, "employee_net")),
        ("RAL commisurata all'esperienza, compresa tra 38.000€ - 42.000€", (38000, None)),
    ],
)
def test_a_basis_word_counts_in_the_figures_clause_and_a_bare_label_only_before_a_price(text, expected):
    pay = run(text).salary
    assert pay and (pay.min, pay.pay_basis) == expected


@pytest.mark.parametrize("text", ["Orario fisso 9-18", "Peso netto 25 kg", "Telefono fisso 02 1234567"])
def test_a_bare_label_before_an_unpriced_number_is_no_pay(text):
    assert run(text).salary is None


@pytest.mark.parametrize(
    ("title", "description", "value", "quote"),
    [
        (
            "Claims Handler - Riservato iscritti ART.1 L. 68/99",
            "Ricerca riservata agli iscritti alla L. 68/99.",
            "l68_art1",
            "Claims Handler",
        ),
        (
            "Front office - Categorie Protette ART 18",
            "Riservata alle categorie protette.",
            "l68_art18",
            "ART 18",
        ),
        ("Impiegato", "Riservata agli iscritti alla L. 68/99.", "l68", "L. 68/99"),
        ("Impiegato", "Riservata agli iscritti alla L. 68/99, art. 1.", "l68_art1", "art. 1"),
        ("Impiegato", "Riservata agli iscritti alla L. 68/99, art. 18.", "l68_art18", "art. 18"),
        (
            "Addetto - Categorie Protette",
            "Risorsa appartenente alle Categorie Protette (Art. 1 L. 68/99).",
            "l68_art1",
            "Art. 1",
        ),
        ("Magazziniere", "Requisiti:\n- Appartenenza alle categorie protette L.68/99", "l68", "L.68/99"),
        (
            "Tecnico IT",
            "La ricerca è rivolta esclusivamente a candidati appartenenti alle Categorie Protette ai sensi "
            "dell'art. 18 della Legge 68/99.",
            "l68_art18",
            "art. 18",
        ),
        (
            "Impiegato",
            "La ricerca è rivolta anche a candidati appartenenti alle categorie protette (L. 68/99).",
            "open_also",
            "rivolta anche a candidati appartenenti alle categorie protette",
        ),
        ("Impiegato", "Ricerca riservata agli iscritti ex L. 68/'99.", "l68", "L. 68/'99"),
        ("Impiegato", "Iscritti alla Legge 12 marzo 1999, n. 68.", "l68", "Legge 12 marzo 1999, n. 68"),
        ("Impiegato", "Riservata alle categorie protette, art. 1 e art. 18 L. 68/99.", "l68_art1", "art. 18"),
        (
            "Impiegato",
            "Riservata alle categorie protette art. 18 L. 68/99 (informativa art. 13).",
            "l68_art18",
            "",
        ),
        (
            "Impiegato",
            "Riservata alle categorie protette L. 68/99. L'art. 18 del contratto si applica.",
            "l68",
            "Riservata",
        ),
        (
            "Impiegato",
            "Ricerca riservata alle categorie protette.\nRequisito: iscrizione L. 68/99 art. 1.",
            "l68_art1",
            "art. 1",
        ),
        ("Impiegato", "Posizione aperta anche part-time, riservata alle categorie protette.", "l68", ""),
        (
            "Impiegato",
            "Rivolta anche a neolaureati, purché iscritti alle categorie protette.",
            "l68",
            "",
        ),
        (
            "Impiegato",
            "La ricerca è rivolta anche\nalle categorie protette.",
            "open_also",
            "rivolta anche\nalle",
        ),
        ("Impiegato", "Riservata alle categorie protette; rivolta anche a neolaureati.", "l68", ""),
        (
            "Sustainability Manager (incl. prot. categories 68/99)",
            "Role.",
            "open_also",
            "incl. prot. categories",
        ),
    ],
)
def test_a_post_reserved_for_the_protected_categories(title, description, value, quote):
    found = run(description, title).reserved_category
    assert found and found.value == value and quote in found.quote


@pytest.mark.parametrize(
    "description",
    [
        "Le selezioni sono aperte a candidati di ogni età, genere, origine, disabilità.",
        "La ricerca è rivolta anche a profili Junior.",
        "Palestra riservata ai dipendenti. Ai sensi dell'art. 13 del Regolamento UE 2016/679.",
        "Costituisce titolo preferenziale l'appartenenza alle categorie protette (L. 68/99).",
        "Saranno valutate con interesse anche le candidature di iscritti alle categorie protette.",
        "Riservato il rispetto delle L. 903/77 e L. 68/99 per entrambi i sessi.",
        "La posizione non è riservata alle categorie protette.",
        "Riservata alle sottocategorie protette.",
        "Riservata alle categorie protettexyz.",
        "Si richiede la conoscenza della L. 68/99.",
        "Posizione aperta anche part-time, in categorie protette.",
        "La ricerca è rivolta anche a persone con lunga esperienza di assistenza alle categorie protette.",
    ],
)
def test_equal_opportunity_and_other_reserved_wording_state_no_reserved_category(description):
    assert run(description, "Impiegato").reserved_category is None


@pytest.mark.parametrize(
    "title",
    [
        "Impiegato L.68/99",
        "Front office - Categorie Protette ART 18",
        "Addetto - Riservato iscritti ART.1 L. 68/99",
    ],
)
def test_the_law_in_the_title_alone_states_no_reserved_category(title):
    assert (
        run(
            "Ali Lavoro ricerca categorie protette legge 68/99 art.1 per azienda cliente.", title
        ).reserved_category
        is None
    )


def test_the_first_open_also_wording_is_the_reserved_category_quote():
    found = run("La ricerca è rivolta anche alle categorie protette (L. 68/99).").reserved_category
    assert found.quote == "rivolta anche alle categorie protette"


def test_one_reserved_mention_beats_an_open_also_one():
    description = (
        "Posizione aperta anche alle categorie protette.\nRequisiti: iscrizione alle categorie protette."
    )
    assert run(description).reserved_category.value == "l68"


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Requisiti: età massima 29 anni.", [("age_limit", "Requisiti: età massima 29 anni")]),
        ("Età compresa tra i 20 e i 35 anni", [("age_limit", "Età compresa tra i 20 e i 35 anni")]),
        ("Età 25-35", [("age_limit", "Età 25-35")]),
        ("Età: 20/30 anni.", [("age_limit", "Età: 20/30 anni")]),
        ("Età 18-30 anni.", [("age_limit", "Età 18-30 anni")]),
        (
            "Si richiede: età max 35 anni, patente B",
            [("age_limit", "Si richiede: età max 35 anni, patente B")],
        ),
        ("Età max 35.", [("age_limit", "Età max 35")]),
        ("Cerchiamo giovani 18-29.", [("age_limit", "Cerchiamo giovani 18-29")]),
        ("Età superiore ai 25 anni.", [("age_limit", "Età superiore ai 25 anni")]),
        (
            "Quota di iscrizione a carico del candidato: 200 euro.",
            [("asks_candidate_to_pay", "Quota di iscrizione a carico del candidato: 200 euro")],
        ),
        ("Età non superiore ai 35 anni.", [("age_limit", "Età non superiore ai 35 anni")]),
        ("Età massima anni 35.", [("age_limit", "Età massima anni 35")]),
        ("Candidati under 30.", [("age_limit", "Candidati under 30")]),
        ("Candidati under 30 anni con patente", [("age_limit", "Candidati under 30 anni con patente")]),
        ("Età massima 18 anni.", [("age_limit", "Età massima 18 anni")]),
        ("Età minima 25 anni.", [("age_limit", "Età minima 25 anni")]),
        ("Rivolto a giovani da 18 a 29 anni.", [("age_limit", "Rivolto a giovani da 18 a 29 anni")]),
        ("Età massima 30 anni\ndi esperienza nel settore", [("age_limit", "Età massima 30 anni")]),
        ("Cerchiamo persone di bella presenza", [("appearance", "Cerchiamo persone di bella presenza")]),
        (
            "E' espressamente richiesto l'invio del CV con fotografia allegata.",
            [("photo", "E' espressamente richiesto l'invio del CV con fotografia allegata")],
        ),
        ("Non serve esperienza. Inviare il CV con foto.", [("photo", "Inviare il CV con foto")]),
        (
            "Non è previsto alcun rimborso e serve un CV con foto.",
            [("photo", "Non è previsto alcun rimborso e serve un CV con foto")],
        ),
        ("Zero esperienza richiesta - bella presenza", [("appearance", "bella presenza")]),
        ("• Zero costi • Bella presenza", [("appearance", "Bella presenza")]),
        ("Senza esperienza? Inviaci il CV con foto.", [("photo", "Inviaci il CV con foto")]),
        ("Nessun problema! Richiesta bella presenza.", [("appearance", "Richiesta bella presenza")]),
        ("Senza esperienza, età massima 29 anni.", [("age_limit", "Senza esperienza, età massima 29 anni")]),
        (
            "Indicare la RAL attuale e desiderata.",
            [("current_salary", "Indicare la RAL attuale e desiderata")],
        ),
        (
            "Bella presenza; è prevista una quota di iscrizione al corso.",
            [
                ("appearance", "Bella presenza"),
                ("asks_candidate_to_pay", "è prevista una quota di iscrizione al corso"),
            ],
        ),
        (
            "Inviare CV con foto. Età massima 30 anni.",
            [("photo", "Inviare CV con foto"), ("age_limit", "Età massima 30 anni")],
        ),
        (
            "Età massima 30 anni. Inviare CV con foto.",
            [("age_limit", "Età massima 30 anni"), ("photo", "Inviare CV con foto")],
        ),
        ("Inviare CV con foto. Allegare foto a figura intera.", [("photo", "Inviare CV con foto")]),
        (
            "Contratto di apprendistato. Età massima 29 anni. Bella presenza.",
            [("appearance", "Bella presenza")],
        ),
    ],
)
def test_wording_that_may_not_comply_is_quoted(description, expected):
    found = run(description, "Barista")
    assert [(issue.value, issue.quote) for issue in found.compliance] == expected
    assert all(issue.quote in found.quotes() for issue in found.compliance)


def test_garanzia_giovani_is_exempt_like_apprenticeship():
    assert run("Programma Garanzia Giovani, età 18-29 anni.", "Addetto").compliance == []


def test_an_age_limit_and_the_experience_beside_it_are_both_read():
    found = run("Età massima 35 anni esperienza minima 2 anni.", "Barista")
    assert [issue.value for issue in found.compliance] == ["age_limit"]
    assert found.min_experience_years and found.min_experience_years.value == 2


@pytest.mark.parametrize(
    ("description", "years"),
    [
        ("Requisiti: cerchiamo giovani con almeno 2 anni di esperienza nel settore.", 2),
        ("Requisiti: esperienza di almeno 2 anni, max 5.", 2),
        ("Requisiti: esperienza pregressa di almeno 5 anni e massima affidabilità.", 5),
        ("Requisiti: esperienza di 3-5 anni, massimo impegno.", 3),
    ],
)
def test_limit_words_are_no_age_words_for_experience(description, years):
    found = run(description, "Addetto")
    assert found.min_experience_years and found.min_experience_years.value == years


@pytest.mark.parametrize(
    ("title", "description", "quote"),
    [
        ("Candidatura Spontanea - Alias", "In Alias crediamo nelle persone.", "Candidatura Spontanea"),
        ("Open Application", "Didn't find a position?", "Open Application"),
        ("Impiegato", "Inviaci la tua autocandidatura.", "autocandidatura"),
        ("Talent Pool – Sales", "Join us.", "Talent Pool"),
        ("Cuoco - Cerchiamo sempre", "Unisciti a noi.", "Cerchiamo sempre"),
        ("Impiegato", "Accettiamo candidature spontanee.", "candidature spontanee"),
        ("Talent Pool – Sales", "Inviaci la tua autocandidatura.", "Talent Pool"),
        ("Candidatura  spontanea", "Unisciti a noi.", "Candidatura  spontanea"),
        ("Candidatura spontanea - Talent Pool", "x", "Candidatura spontanea"),
        ("Open Applications 2027", "x", "Open Applications"),
        ("Talent Pools - Engineering", "x", "Talent Pools"),
        ("Join our Talent Communities", "x", "Talent Communities"),
    ],
)
def test_an_open_application_is_evergreen(title, description, quote):
    found = run(description, title).evergreen
    assert found and found.value is True and found.quote == quote


@pytest.mark.parametrize(
    "description",
    [
        "Contratto di apprendistato. Età massima 29 anni.",
        "Esperienza di massimo 10 anni di esperienza nel ruolo.",
        "Esperienza di massimo 10 anni nel settore.",
        "Esperienza: max 10 anni nel ruolo.",
        "Max 35 persone per turno.",
        "Esperienza: max 10 anni.",
        "Si richiede: max 35 anni, patente B",
        "Contratto rinnovabile per un massimo di 10 anni.",
        "Garanzia massima 10 anni.",
        "Nessun costo a carico del candidato.",
        "Il corso è gratuito, nessun costo a carico dei candidati.",
        "Vitto e alloggio a carico del candidato.",
        "Si prega di indicare la retribuzione percepita.",
        "Età minima 18 anni.",
        "Età: 18 anni compiuti.",
        "Requisiti: aver compiuto la maggiore età (18 anni).",
        "Under 18 non ammessi.",
        "We are a team of under 50 people.",
        "Our office is under 10 minutes from the station.",
        "Our team's average age is 30 years.",
        "Età media 30 anni.",
        "Siamo un team di giovani da 15 anni sul mercato.",
        "Formiamo giovani da oltre 20 anni.",
        "Garantiamo la massima cura da 30 anni.",
        "Garantiamo la massima qualità da 30 anni.",
        "Non è prevista età massima 30 anni.",
        "L'annuncio è rivolto a persone di tutte le età e nazionalità (ex L. 903/77).",
        "Non è richiesto l'invio del CV con foto.",
        "Nessun investimento iniziale richiesto.",
        "Nessun investimento iniziale.",
        "Senza quota di iscrizione.",
        "Possibilità di quota di partecipazione agli utili.",
        "Una forte presenza sul territorio nazionale.",
    ],
)
def test_apprenticeship_ages_experience_and_equal_opportunity_lines_are_no_compliance_issue(description):
    assert run(description, "Barista").compliance == []


def test_a_negator_cut_by_the_window_start_is_no_negator():
    text = "Cannon " + "a" * 75 + " bella presenza"
    assert negator_before(text, text.index("bella")) is None
    assert negator_before("Il non " + "a" * 75 + " bella presenza", 83) is not None


@pytest.mark.parametrize(
    "text",
    [
        # Known limit: the comma ends the negator's reach.
        "You will not, however, need to be based in the EU.",
        "Zero esperienza richiesta - must be based in the EU.",
        "No relocation help: you must be based in the EU.",
        "No visa sponsorship? You must be based in the EU.",
    ],
)
def test_a_negator_stops_at_clause_punctuation(text):
    assert run(text).region_restrictions


def test_a_next_word_negator_cancels_only_the_next_word():
    assert run("Zero meetings culture and you must be based in the EU.").region_restrictions
    found = run("Aperto anche a candidati senza esperienza o neolaureati.", "Addetto vendite")
    assert found.seniority_inferred and found.seniority_inferred.value == "entry"


@pytest.mark.parametrize(
    ("text", "word", "negated"),
    [
        ("senza turni notturni", "turni", True),
        ("Nessuno smart working", "smart", True),
        ("senza l'esperienza richiesta", "esperienza", True),
        ("senza un CV con foto", "CV", True),
        ("senza esperienza o neolaureati", "neolaureati", False),
        ("non è richiesto il CV", "CV", True),
        ("senza alcuna esperienza", "esperienza", False),
        ("nessuna precedente esperienza", "esperienza", False),
        ("nessun'esperienza", "esperienza", True),
        ("nessun’ esperienza", "esperienza", True),
    ],
)
def test_next_word_negators_skip_only_an_article(text, word, negated):
    assert (negator_before(text, text.index(word)) is not None) == negated


@pytest.mark.parametrize(
    "description",
    [
        "Application deadline: 1 March.",
        "Open applications to the pool are closed.",
        "Il talento conta.",
        "We'll keep your CV for future opportunities.",
        "Join our talent community.",
        "Cerchiamo sempre di innovare.",
        "Submit an open application through our careers page.",
        "Reopen application window",
    ],
)
def test_a_specific_vacancy_is_not_evergreen(description):
    assert run(description, "Backend Developer").evergreen is None


@pytest.mark.parametrize("title", ["Reopen Application", "Talent Pooling Lead"])
def test_a_phrase_inside_a_longer_word_in_the_title_is_not_evergreen(title):
    assert run("x", title).evergreen is None


def test_practical_requirements_are_flags_with_their_quote_never_skills():
    description = (
        "Requisiti:\n- Patente B, automunito/a\n"
        "- Disponibilità a lavorare su turni, anche notturni\n"
        "- Disponibilità a trasferte\n- Reperibilità a rotazione\n"
        "- Attestato HACCP, patentino muletto e patentino PLE\n- Conoscenza di SAP"
    )
    found = run(description, "Magazziniere")
    assert [(item.value, item.quote) for item in found.practical] == [
        ("driving_licence", "Patente B"), ("own_car", "automunito/a"), ("shifts", "su turni"),
        ("nights_weekends", "anche notturni"), ("travel", "Disponibilità a trasferte"),
        ("on_call_duty", "Reperibilità a rotazione"),
    ]  # fmt: skip
    assert [(item.value, item.quote) for item in found.certificates] == [
        ("HACCP", "Attestato HACCP"), ("muletto", "patentino muletto"), ("PLE", "patentino PLE"),
    ]  # fmt: skip
    assert [skill.id for skill in found.skills] == ["sap"]


@pytest.mark.parametrize(
    "description",
    [
        "Orario di giornata, senza turni notturni.",
        "Non è richiesta la patente B.",
        "Turni unici, servizio in turno unico.",
        "Capo Turno di reparto.",
        "Rimborso spese per le trasferte.",
        "Le informazioni sono reperibili sul sito.",
        "We are looking for people who like simple tools.",
        "Azienda leader nella produzione di carrelli elevatori cerca impiegato.",
        "Il nostro magazzino dispone di carrelli elevatori di ultima generazione.",
        "Azienda produttrice di piattaforme di lavoro elevabili cerca tecnico.",
        "Azienda certificata HACCP cerca cuoco.",
        "Ottima reperibilità dei ricambi.",
        "Gestirai la pianificazione dei turni del reparto.",
        "Il primo dei turni di colloqui si terrà a maggio.",
        "Crediamo in un ciclo continuo di miglioramento.",
        "Servizio clienti attivo anche nel weekend.",
        "Non è richiesto un attestato HACCP.",
    ],
)
def test_negated_or_other_wording_states_no_practical_requirement(description):
    found = run(description, "Operaio")
    assert (found.practical, found.certificates) == ([], [])


def test_a_negated_mention_is_skipped_and_the_next_one_quoted():
    found = run("Non è richiesta la patente B per il colloquio.\nRequisiti: patente di guida.", "Autista")
    assert [(item.value, item.quote) for item in found.practical] == [("driving_licence", "patente di guida")]


@pytest.mark.parametrize("quote", ["PatenteB", "patente  B"])
def test_a_practical_phrase_matches_with_any_spacing(quote):
    found = run(f"Requisiti: {quote}.", "Autista")
    assert [(item.value, item.quote) for item in found.practical] == [("driving_licence", quote)]


@pytest.mark.parametrize(
    ("description", "value", "quote"),
    [
        ("Disponibilità a effettuare trasferte in Italia.", "travel", "Disponibilità a effettuare trasferte"),
        ("Disponibilità a svolgere trasferte.", "travel", "Disponibilità a svolgere trasferte"),
        ("Disponibilità a turni notturni.", "nights_weekends", "turni notturni"),
        ("Lavoro su turni diurni e notturni.", "nights_weekends", "turni diurni e notturni"),
        ("Orario: lavoro in turnazione.", "shifts", "in turnazione"),
        ("Disponibilità a lavorare il sabato e la domenica.", "nights_weekends", "il sabato e la domenica"),
        ("Disponibilità a lavorare nei giorni festivi.", "nights_weekends", "giorni festivi"),
        ("Requisiti: patente di categoria B.", "driving_licence", "patente di categoria B"),
    ],
)
def test_common_practical_wording(description, value, quote):
    found = run(description, "Operaio").practical
    assert (value, quote) in [(item.value, item.quote) for item in found]


def test_a_forklift_operator_licence_is_the_muletto_certificate():
    found = run("Requisiti: patentino carrellista in corso di validità.", "Magazziniere").certificates
    assert [(item.value, item.quote) for item in found] == [("muletto", "patentino carrellista")]


def test_an_agency_signal_is_never_cancelled_by_a_negator():
    text = "Non è un contratto di somministrazione."
    found = run(text, "Operaio", company="Ali Professional").agency_signals
    quote = "contratto di somministrazione"
    assert [(item.value, item.quote) for item in found] == [("somministrazione", quote)]
