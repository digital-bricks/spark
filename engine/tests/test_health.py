"""health: a person's health or disability flagged, the product's words left alone."""

import unittest

from engine import health


class Flags(unittest.TestCase):
    def f(self, text, lang="fr", names=()):
        return health.flag({"text": text}, lang, list(names))

    def test_a_persons_health(self):
        for text in ["Je suis malade depuis lundi.", "Il a été opéré du genou.", "Ma femme est enceinte.",
                     "Elle est en arrêt maladie.", "Tu as vu ton kiné ?", "J'ai rendez-vous à l'hôpital."]:
            self.assertEqual(self.f(text), ["health"], text)

    def test_a_named_persons_disability(self):
        self.assertEqual(self.f("Hugo est paraplégique depuis 2010.", names=["Hugo"]), ["health"])

    def test_the_products_words_alone(self):
        for text in ["Le fauteuil doit passer l'essai clinique.", "Les utilisateurs veulent rouler en forêt.",
                     "On envoie le dossier à l'ANSM.", "La batterie tient deux heures."]:
            self.assertEqual(self.f(text), [], text)

    def test_english(self):
        self.assertEqual(self.f("My dad is in hospital.", "en"), ["health"])
        self.assertEqual(self.f("The wheelchair market is growing.", "en"), [])

    def test_short_terms_are_whole_words(self):
        self.assertEqual(health.terms_in("I will illustrate it", "en"), [])
        self.assertEqual(health.terms_in("I was ill", "en"), ["ill"])

    def test_the_users_choice_wins(self):
        lines = [{"text": "Je suis malade."}, {"text": "Je suis malade.", "masked": False}, {"text": "Rien.", "masked": True}]
        self.assertEqual(health.flag_all(lines, "fr", []), 2)
        self.assertEqual([health.masked(l) for l in lines], [True, False, True])


if __name__ == "__main__":
    unittest.main()
