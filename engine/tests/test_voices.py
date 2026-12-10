"""voices: the pieces, Ward against a brute-force Ward, the silhouette, the choice of k."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from engine import voices

NO_TOOLS = voices.available()


class Pieces(unittest.TestCase):
    def w(self, word, a, b):
        return {"word": word, "start": a, "end": b}

    def test_cut_at_pauses_and_sentence_ends(self):
        seg = {"start": 0, "end": 5, "words": [self.w(" Tu", 0, .2), self.w(" viens", .2, .6), self.w(" ?", .6, .7),
                                                self.w(" Oui.", .8, 1.0), self.w(" Et", 1.6, 1.8), self.w(" puis", 1.8, 2)]}
        ps = voices.pieces([seg])
        self.assertEqual([len(p["words"]) for p in ps], [3, 1, 2])
        self.assertEqual((ps[2]["start"], ps[2]["end"]), (1.6, 2))

    def test_segment_without_words_is_one_piece(self):
        self.assertEqual(voices.pieces([{"start": 1, "end": 2}])[0]["words"], [])

    def test_short_piece_takes_its_neighbour(self):
        ps = [{"segment": 0, "start": 0}, {"segment": 0, "start": 1}, {"segment": 1, "start": 5}]
        self.assertEqual(voices.neighbour(ps, {0: 1, 2: 0}, 1), 1)
        self.assertEqual(voices.neighbour(ps, {0: 1}, 2), 1)


@unittest.skipIf(NO_TOOLS, NO_TOOLS)
class Grouping(unittest.TestCase):
    def brute(self, x, k):
        """Ward the slow way: merge the two clusters whose union adds least to the within-cluster sum of squares."""
        import numpy as np
        groups = [[i] for i in range(len(x))]
        while len(groups) > k:
            best = None
            for a in range(len(groups)):
                for b in range(a + 1, len(groups)):
                    ga, gb = x[groups[a]], x[groups[b]]
                    cost = len(ga) * len(gb) / (len(ga) + len(gb)) * ((ga.mean(0) - gb.mean(0)) ** 2).sum()
                    if best is None or cost < best[0]:
                        best = (cost, a, b)
            _, a, b = best
            groups[a] += groups.pop(b)
        labels = [0] * len(x)
        for g, members in enumerate(groups):
            for i in members:
                labels[i] = g
        return labels

    def same_partition(self, a, b):
        return len({(x, y) for x, y in zip(a, b)}) == len(set(a)) == len(set(b))

    def test_ward_matches_brute_force(self):
        import numpy as np
        rng = np.random.default_rng(7)
        for trial in range(5):
            x = rng.normal(size=(24, 5))
            merges = voices.ward(x)
            heights = [h for _, _, h in merges]
            self.assertEqual(heights, sorted(heights))
            for k in (2, 3, 5):
                self.assertTrue(self.same_partition(voices.cut(merges, len(x), k), self.brute(x, k)), (trial, k))

    def voices_of(self, k, n=30, spread=0.15, seed=1):
        import numpy as np
        rng = np.random.default_rng(seed)
        centres = rng.normal(size=(k, 64))
        x = np.vstack([c + spread * rng.normal(size=(n, 64)) for c in centres])
        return x / np.linalg.norm(x, axis=1, keepdims=True), [g for g in range(k) for _ in range(n)]

    def test_k_from_the_silhouette(self):
        for k in (2, 3, 4):
            x, truth = self.voices_of(k)
            labels, how = voices.group(x)
            self.assertEqual(how["k"], k)
            self.assertTrue(self.same_partition(labels, truth))

    def test_one_voice_stays_one(self):
        import numpy as np
        rng = np.random.default_rng(3)
        x = rng.normal(size=(1, 64)) + 0.05 * rng.normal(size=(40, 64))
        x /= np.linalg.norm(x, axis=1, keepdims=True)
        labels, how = voices.group(x)
        self.assertEqual(how["k"], 1, how)
        self.assertEqual(set(labels), {0})

    def test_assign_short_pieces_to_the_nearest_voice(self):
        x, truth = self.voices_of(2, seed=4)
        self.assertEqual(voices.assign(x, truth, x[[0, 45]]), [0, 1])


SAY = shutil.which("say")


@unittest.skipIf(NO_TOOLS or not SAY, NO_TOOLS or "needs macOS's say")
class TwoVoices(unittest.TestCase):
    """Two of macOS's French voices taking turns, the words timed from where each sentence was put: the voices found
    and every sentence given to its own."""

    SENTENCES = [("Jacques", "Bonjour, on reprend ce qu'on avait dit la semaine dernière sur le prototype."),
                 ("Thomas", "Oui, j'ai regardé les devis du fabricant, ils sont arrivés lundi matin."),
                 ("Jacques", "Très bien. Il faudrait que tu m'envoies le plus cher et le moins cher."),
                 ("Thomas", "D'accord, je te les envoie ce soir avec mes remarques sur les délais."),
                 ("Jacques", "Et pour la batterie, est-ce qu'on garde celle du modèle de base ?"),
                 ("Thomas", "Je pense que oui, elle tient largement deux heures en ville."),
                 ("Jacques", "Parfait, alors on part là-dessus et on en reparle jeudi prochain."),
                 ("Thomas", "Ça me va, je mettrai la réunion dans le calendrier.")]

    def test_two_voices(self):
        import numpy as np
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            segments, parts, t = [], [], 0.0
            for i, (voice, text) in enumerate(self.SENTENCES):
                aiff = tmp / f"{i}.aiff"
                subprocess.run([SAY, "-v", voice, "-o", str(aiff), text], check=True)
                wav = tmp / f"{i}.wav"
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(aiff), "-ac", "1", "-ar", "16000", str(wav)],
                               check=True)
                length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                               "csv=p=0", str(wav)], capture_output=True, text=True).stdout)
                ws = text.split()
                step = length / len(ws)
                segments.append({"start": t, "end": t + length, "text": text, "words": [
                    {"word": " " + w, "start": round(t + k * step, 3), "end": round(t + (k + 1) * step - 0.01, 3)}
                    for k, w in enumerate(ws)]})
                parts.append(wav)
                t += length + 0.5
            listing = tmp / "list.txt"
            listing.write_text("".join(f"file '{p}'\nfile '{tmp / 'gap.wav'}'\n" for p in parts))
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "0.5",
                            str(tmp / "gap.wav")], check=True)
            audio = tmp / "both.wav"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                            "-c:a", "pcm_s16le", str(audio)], check=True)
            found = voices.split_track(audio, segments)
        self.assertEqual(found["how"]["k"], 2, found["how"])
        by_sentence = [{p["voice"] for p in found["pieces"] if p["segment"] == i} for i in range(len(self.SENTENCES))]
        self.assertTrue(all(len(v) == 1 for v in by_sentence), by_sentence)
        jacques = {next(iter(v)) for v, (who, _) in zip(by_sentence, self.SENTENCES) if who == "Jacques"}
        thomas = {next(iter(v)) for v, (who, _) in zip(by_sentence, self.SENTENCES) if who == "Thomas"}
        self.assertEqual((len(jacques), len(thomas)), (1, 1))
        self.assertNotEqual(jacques, thomas)
        self.assertTrue(found["prints"])


if __name__ == "__main__":
    unittest.main()
