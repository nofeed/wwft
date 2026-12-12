"""The languages wwft reads in ads, by code: each one's English name and the words core names it by."""

LANGUAGES: dict[str, tuple[str, tuple[str, ...]]] = {
    "en": ("English", ("english", "englisch", "anglais", "inglés", "ingles")),
    "it": ("Italian", ("italian", "italiano", "italiana", "italienisch", "italien")),
    "de": ("German", ("german", "deutsch", "allemand", "alemán", "aleman")),
    "fr": ("French", ("french", "französisch", "franzoesisch", "francais", "français", "francés", "frances")),
    "es": ("Spanish", ("spanish", "spanisch", "espagnol", "español", "espanol")),
    "pt": ("Portuguese", ("portuguese", "portugiesisch", "portugais", "portugués")),
    "nl": ("Dutch", ("dutch", "niederländisch", "néerlandais")),
    "ru": ("Russian", ("russian", "russisch")),
    "zh": ("Chinese", ("chinese", "chinesisch", "mandarin")),
    "ja": ("Japanese", ("japanese", "japanisch")),
    "ar": ("Arabic", ("arabic", "arabisch")),
}
