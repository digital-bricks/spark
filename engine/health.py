"""health: the lines of a meeting that tie a person to their health or a disability.

Nothing about anyone's health or disability goes into the proposals by default (the rule as first asked
for, in French: "Rien sur la santé ni le handicap de personne"). Before a model reads the transcript, each line is checked here, on the Mac, by rules:
a health or disability word, and something that makes it about a person (a pronoun, a possessive, a name of the
meeting). A flagged line is masked in what the model reads unless the user unmasks it, an item citing it is marked
and starts unticked, and the flag stays in the package (`flags: ["health"]`) for whatever reads it next.

A medical-device team talks about health all day, so the words that are also the product's ("patients", "fauteuil"
alone, "essai clinique") need a person beside them. The rules will be wrong both ways: they are a flag shown to the
user, who can mask or unmask any line, never a promise.
"""

import re
import unicodedata

# Words that, said of a person, are about their health or a disability. Stems: matched at the start of a word.
TERMS = {
    "fr": ["malad", "santé", "hôpita", "hosto", "urgences", "opéré", "opération du", "chirurg", "médecin", "docteur",
           "généraliste", "kiné", "rééduc", "traitement", "médicament", "ordonnance", "diagnost", "enceinte",
           "grossesse", "accouch", "fausse couche", "cancer", "tumeur", "chimio", "radiothérap", "dépress", "burn-out",
           "burn out", "anxi", "psychiatr", "psycholog", "thérap", "arrêt maladie", "arrêt de travail", "handicap",
           "paraplég", "tétraplég", "paralys", "fauteuil roulant", "en fauteuil", "amput", "blessé", "blessure",
           "fractur", "douleur", "mal au dos", "mal de dos", "migraine", "avc", "infarctus", "diabèt", "covid",
           "fièvre", "grippe", "convalesc", "invalidit", "mdph", "aah", "escarre", "sonde", "vessie", "incontinen"],
    "en": ["ill", "illness", "sick", "health", "hospital", "surgery", "operation", "doctor", "gp", "physio",
           "rehab", "treatment", "medication", "prescription", "diagnos", "pregnan", "miscarr", "cancer", "tumour",
           "tumor", "chemo", "depress", "burnout", "burn-out", "anxiety", "psychiatr", "therap", "sick leave",
           "disab", "parapleg", "quadripleg", "tetrapleg", "paralys", "wheelchair", "amputat", "injur", "fractur",
           "pain", "migraine", "stroke", "heart attack", "diabet", "covid", "fever", "flu"],
}
# What makes it about a person: first, second and third person singular, possessives, "chez", someone's name.
PERSON = {
    "fr": ["je", "j", "moi", "me", "m", "mon", "ma", "mes", "tu", "t", "toi", "ton", "ta", "tes", "il", "elle",
           "lui", "son", "sa", "ses", "vous", "votre", "vos", "sœur", "frère", "mère", "père", "femme", "mari",
           "fils", "fille", "copine", "copain", "enfant", "bébé"],
    "en": ["i", "me", "my", "mine", "you", "your", "he", "she", "him", "her", "his", "hers", "wife", "husband",
           "son", "daughter", "mum", "mom", "dad", "sister", "brother", "baby", "kid"],
}
WORD = re.compile(r"[\w'’-]+", re.UNICODE)


def fold(text: str) -> str:
    """Lower case, apostrophes as spaces ("j'ai" → "j ai"), accents kept (é is not e in "opéré")."""
    return unicodedata.normalize("NFC", text.lower()).replace("’", " ").replace("'", " ")


def terms_in(text: str, lang: str) -> list[str]:
    t = " " + fold(text)
    found = []
    for term in TERMS.get(lang, []) + (TERMS["fr"] if lang != "fr" else []) + (TERMS["en"] if lang != "en" else []):
        # a stem at the start of a word; a whole word when it is short ("ill", "gp", "avc", "aah")
        pattern = r"(?<![\w])" + re.escape(term) + (r"(?![\w])" if len(term) <= 3 else "")
        if re.search(pattern, t):
            found.append(term)
    return sorted(set(found))


def about_a_person(text: str, lang: str, names: list[str]) -> bool:
    words = set(WORD.findall(fold(text)))
    people = set(PERSON.get(lang, [])) | set(PERSON["fr"] if lang == "fr" else PERSON["en"])
    if words & people:
        return True
    return any(n and fold(n) in fold(text) for n in names)


def flag(line: dict, lang: str, names: list[str]) -> list[str]:
    """The flags of one transcript line: ["health"] when it ties a person to their health or a disability."""
    terms = terms_in(line.get("text", ""), lang)
    return ["health"] if terms and about_a_person(line["text"], lang, names) else []


def flag_all(lines: list[dict], lang: str, names: list[str]) -> int:
    """Every line flagged in place (`flags`, `health_terms`); a line the user masked or unmasked by hand keeps the
    user's choice (`masked`: true or false). Returns how many are masked."""
    count = 0
    for line in lines:
        found = flag(line, lang, names)
        others = [f for f in line.get("flags", []) if f != "health"]
        line["flags"] = others + found
        if found:
            line["health_terms"] = terms_in(line["text"], lang)
        else:
            line.pop("health_terms", None)
        if masked(line):
            count += 1
    return count


def masked(line: dict) -> bool:
    """Whether the model reads this line masked: the user's choice when they made one, else the flag."""
    if "masked" in line:
        return bool(line["masked"])
    return "health" in line.get("flags", [])


MASK = {"fr": "[passage masqué : santé]", "en": "[passage masked: health]"}
