"""The language an ad is written in, from how many of each language's function words it uses."""

import re

from wwft.extraction.models import AdLanguage, Stated

_STOPWORDS = {
    "EN": "the and of to in for with you we our is are will have your be as on that this an or at by from",
    "IT": "il lo la gli le di che e un una per con del della dei delle nel nella sono si non come alla ai "
    "al da su più dell siamo cerchiamo",
    "DE": "der die das und ist mit für von sie wir ein eine den zu auf im dem nicht auch werden deine "
    "dein als bei",
    "FR": "le la les des et est une un pour dans que vous nous avec sur du au aux en ce qui votre notre",
    "ES": "el la los las y es una un para con que de en por su nuestro del al se como más",
    "PT": "o os as e é uma um para com que de em por seu nosso do da dos das não você",
    "NL": "de het een en van ik je we voor met op te dat niet zijn wij ons bij",
}
_WORDS = {code: frozenset(words.split()) for code, words in _STOPWORDS.items()}
_TOKEN = re.compile(r"[^\W\d_]+", re.UNICODE)
SAMPLE_CHARS = 3000
MIN_HITS = 8
MARGIN = 1.3
QUOTE_CHARS = 60


def _quote(description: str) -> str:
    first = next((line.strip() for line in description.splitlines() if line.strip()), "")
    if len(first) <= QUOTE_CHARS:
        return first
    return first[:QUOTE_CHARS].rsplit(" ", 1)[0]


def ad_language(description: str) -> Stated[AdLanguage] | None:
    """IT, EN or other; None when no language clearly wins (a mix, or too little text)."""
    tokens = [t.lower() for t in _TOKEN.findall(description[:SAMPLE_CHARS])]
    scores = sorted(((sum(t in words for t in tokens), code) for code, words in _WORDS.items()), reverse=True)
    (best, code), (second, _) = scores[0], scores[1]
    if best < MIN_HITS or best < second * MARGIN:
        return None
    value: AdLanguage = code if code in {"IT", "EN"} else "other"  # type: ignore[assignment]
    return Stated(
        value=value, quote=_quote(description), confidence=min(0.95, 0.6 + 0.35 * (1 - second / best))
    )
