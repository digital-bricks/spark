#!/usr/bin/env python3
"""The room's activity fixture, made by an activity-authoring tool as it is, and the same activity with the
change this repository proposes for the skill's template (the room contract: window.sparkRoom). The skill is read and
run, never edited: the change is applied here, to a copy of what it built.

    python3 room/fixtures/make.py            -> for-since.html (as the skill makes it), for-since-contract.html
"""
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = Path(os.environ["ACTIVITY_SKILL"]) if os.environ.get("ACTIVITY_SKILL") else next(Path.home().glob(".claude/skills/synced/*/digital-bricks-activites"), None)

# The proposed change: 3 hooks in the engine of assets/template.html. Outside a lesson room
# window.sparkRoom is undefined and none of it runs.
HELPERS = r"""
/* ---------- Spark's lesson room (window.sparkRoom): optional, nothing happens outside a room ---------- */
var SR = window.sparkRoom || null;
function srTexts(sel) { return Array.prototype.map.call(stage.querySelectorAll(sel), function (n) { return n.textContent.trim(); }); }
function srGiven(step) {
  if (step.type === 'order') return srTexts('.dropzone .chip').join(' ');
  if (step.type === 'sort') return Array.prototype.map.call(stage.querySelectorAll('.dropzone'), function (z, i) {
    return (step.cats[i] ? step.cats[i].label : i) + ' ' + Array.prototype.map.call(z.querySelectorAll('.chip'), function (c) { return c.textContent.trim(); }).join(', ');
  });
  var v = Array.prototype.map.call(stage.querySelectorAll('input.gap, input.field'), function (i) { return i.value; })
    .concat(srTexts('.blank'), srTexts('.opt.ok, .opt.no'));
  return v.length > 1 ? v : v[0];
}
function srExpected(step) {
  if (step.type === 'choice') return list(step.answer).map(function (a) { var o = step.options[a]; return typeof o === 'string' ? o : o.text; }).join(' / ');
  if (step.type === 'type') return list(step.answer)[0];
  if (step.type === 'cloze') return step.blanks.map(function (b) { return list(b.answer)[0]; });
  if (step.type === 'order') return step.chunks.join(' ');
  if (step.type === 'sort') return step.cats.map(function (c, i) { return c.label + ' ' + step.items.filter(function (it) { return it.cat === i; }).map(function (it) { return it.text; }).join(', '); });
  return undefined;
}
"""
HOOKS = [
    # each answer checked: what was given, what was expected, right or not, which try
    ("  var res = cur.check();\n",
     "  var res = cur.check();\n"
     "  if (SR) SR.result({ id: 'Q' + (idx + 1), type: step.type, prompt: step.prompt || step.instruction, given: srGiven(step), "
     "expected: srExpected(step), ok: !!res.ok, attempt: attempts + 1, explain: step.explain });\n"),
    # where the learner is: enough to know how far they got
    ("function goTo(i) {\n  stopAudio(); idx = i; attempts = 0; phase = 'answering'; cur = null; stage.innerHTML = ''; paintDots();\n",
     HELPERS + "function goTo(i) {\n  stopAudio(); idx = i; attempts = 0; phase = 'answering'; cur = null; stage.innerHTML = ''; paintDots();\n"
     "  if (SR) SR.state({ step: i, of: steps.length, title: DATA.title });\n"),
    # the moment the learner reached the end
    ("function renderSummary() {\n", "function renderSummary() {\n  if (SR) SR.note('Reached the summary');\n"),
]


def main() -> int:
    if not SKILL:
        print("the digital-bricks-activites skill is not on this computer (~/.claude/skills/synced/*/)")
        return 1
    plain = HERE / "for-since.html"
    subprocess.run([sys.executable, str(SKILL / "scripts" / "build_activity.py"), str(HERE / "for-since.json"), str(plain)], check=True)
    html = plain.read_text()
    if "window.sparkRoom" in html:  # the skill's new version (2026-12-06) has the hooks itself: nothing to add
        (HERE / "for-since-contract.html").write_text(html)
        print(f"-> {plain.name}, for-since-contract.html (the skill reports to window.sparkRoom itself)")
        return 0
    for old, new in HOOKS:
        if html.count(old) != 1:
            print(f"the template changed: {old.strip()[:50]!r} is not there once")
            return 1
        html = html.replace(old, new)
    (HERE / "for-since-contract.html").write_text(html)
    print(f"-> {plain.name}, for-since-contract.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
