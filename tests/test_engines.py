"""Self-checks for the engines' judgment rules. Run: python3 -W ignore tests/test_engines.py"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ENGINES = Path(__file__).resolve().parent.parent / "engines"
VAULT = Path(tempfile.mkdtemp())
os.environ["OPEN_BRAIN_VAULT"] = str(VAULT)
for folder in ("autolink", "engine", "course-engine", "retrieval-eval"):
    sys.path.insert(0, str(ENGINES / folder))

import course_build  # noqa: E402
import eval_retrieval  # noqa: E402
import ln_lint  # noqa: E402
import rlib  # noqa: E402
from patterns import classify_links  # noqa: E402


def write(rel, text):
    path = VAULT / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Links(unittest.TestCase):
    def check(self, body, *expected):
        self.assertEqual(classify_links(body), list(expected))

    def test_verb_does_not_cross_the_line_or_the_previous_link(self):
        self.check("- Contradicts [[A]]\n- Reinforces [[B]]", ("A", "contradice"), ("B", "refuerza"))
        self.check("Extends [[A]] and is unlike [[B]]", ("A", "extiende"), ("B", "menciona"))

    def test_negated_verb_is_a_mention(self):
        for text in ("This does not contradict [[A]]", "It doesn’t really support [[A]]", "No contradice [[A]]"):
            self.check(text, ("A", "menciona"))
        self.check("It not only contradicts [[A]]", ("A", "contradice"))

    def test_enumeration_shares_the_verb(self):
        self.check("Extends [[A]], [[B]] and [[C|c]]", ("A", "extiende"), ("B", "extiende"), ("C", "extiende"))

    def test_contrast_is_not_contradiction(self):
        self.check("- Contrasts with [[A]]\n- In tension with [[B]]", ("A", "contrasta"), ("B", "contradice"))

    def test_declared_connection_wins_over_prose(self):
        self.check("This contradicts [[A]] at first.\n\n> - Refines [[A]] by scope", ("A", "refina"))


class Course(unittest.TestCase):
    def outcome(self, *items, result="pass"):
        body = "\n".join(f"### {i} — t\n- state: {state}\n\n**Prompt:** q\n\n> {answer}\n" for i, state, answer in items)
        write("Skills/D/S/practice-export.md", "# Practice export\n\n## Exercises\n\n" + body)
        return course_build.record_outcome("D", "S", result)

    def test_pass_needs_an_answered_exercise_and_scenario(self):
        refused = [
            [("E1", "i_dont_know", "not sure"), ("S1", "answered", "my plan")],
            [("E1", "answered", "own words"), ("S1", "pending", "_(empty)_")],
            [("E1", "answered", "_(empty)_"), ("S1", "answered", "my plan")],  # Save on an empty box
        ]
        state = VAULT / "Skills/skill_mastery_state.yaml"
        if state.exists():
            state.unlink()
        for items in refused:
            self.assertFalse(self.outcome(*items)["ok"], items)
        self.assertFalse(state.exists(), "a refused pass wrote the mastery state")

    def test_answer_that_was_later_revealed_counts(self):
        self.assertTrue(self.outcome(("E1", "revealed", "own words"), ("S1", "draft", "my plan"))["ok"])

    def test_fail_is_always_recorded(self):
        self.assertTrue(self.outcome(("E1", "pending", "_(empty)_"), result="fail")["ok"])

    def test_pass_without_export_is_refused(self):
        self.assertFalse(course_build.record_outcome("D", "Missing", "pass")["ok"])


class Quotes(unittest.TestCase):
    SOURCE = ln_lint.index_source(
        "In the study, 12% of the users who missed one day dropped out of the program within a "
        "month, and it was difﬁcult to bring them\nback to the routine. Savingsincumulative terms rose by10.4% overall.")

    def test_quotes(self):
        cases = {
            "of the users who missed one day dropped out of the program": "found",
            "12% of the users who missed one day … difficult to bring them back": "found",
            "of the users who missed one day dropped out of the program (p. 83)": "found",
            "savings in cumulative terms": "found",
            "cumulative terms rose by 10.4% overall": "found",
            "13% of the users who missed one day dropped out": "missing",
            "2% of the users who missed one day dropped out": "missing",
            "most of the people who fail once will never come back": "missing",
            "of the users who missed one day dropped out of the gym in winter": "partial",
            "dropped it": None,
            "los usuarios que no lo hacen un día se van de la prueba en un mes": None,
        }
        for quote, expected in cases.items():
            self.assertEqual(ln_lint.quote_in_source(quote, self.SOURCE), expected, quote)

    def test_lint_reports_only_the_invented_quote(self):
        note = write("Literature Notes/XX - n.md", '---\ntype: literature\n---\n'
                     '> "of the users who missed one day\n> dropped out of the program" — A\n\n'
                     '> "most of the people who fail once will never come back" — A\n')
        found = [v for v in ln_lint.lint_file(note, self.SOURCE)["violations"] if v["rule"] == "L18"]
        self.assertEqual(len(found), 1)
        self.assertNotIn("L18", [v["rule"] for v in ln_lint.lint_file(note)["violations"]])


class Withdrawn(unittest.TestCase):
    def test_marks_and_prior(self):
        body = "\n---\nSmall routines survive bad days.\n"
        write("Permanent Notes/Live.md", "---\ntype: permanent\nendorsement_state: endorsed" + body)
        write("Permanent Notes/Old.md", "---\ntype: permanent\nendorsement_state: unendorsed   # was endorsed\n"
              "unendorsed_reason: one author only" + body)
        write("Permanent Notes/Rejected/Bad.md", "---\ntype: permanent\nendorsement_state: rejected" + body)
        write("Resources/Review Queue.md",
              "- 2026-12-01 · [[Live|routines survive]] · contradicts_claim · source: x\n"
              "- 2026-12-02 · [[Old]] · weakens_claim · source: y · RESOLVED\n")
        ix = rlib.build_index(str(VAULT))
        eval_retrieval._MODELS.pop("prior", None)
        prior = eval_retrieval.note_prior(str(VAULT), ix)
        self.assertEqual([r for r in prior if r.startswith("Permanent")], [os.path.join("Permanent Notes", "Live.md")])

        cache = VAULT / ".cache"
        cache.mkdir()
        eval_retrieval.IX_PATH = str(cache / "index.json")
        ix.save(eval_retrieval.IX_PATH)
        eval_retrieval.models = lambda *a: (None, None, None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            eval_retrieval.cmd_retrieve(str(VAULT), "small routines bad days", 10, "survive", True, sidecar=False)
        rows = {r["title"]: r for r in json.loads(out.getvalue())["candidates"]}
        self.assertEqual(rows["Old"]["withdrawn"], {"state": "unendorsed", "reason": "one author only"})
        self.assertEqual(rows["Bad"]["withdrawn"]["state"], "rejected")
        self.assertNotIn("withdrawn", rows["Live"])
        self.assertEqual(len(rows["Live"]["open_reviews"]), 1)
        self.assertNotIn("open_reviews", rows["Old"])


if __name__ == "__main__":
    unittest.main()
