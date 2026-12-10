# Conventions

## How this file is used

The rules below are read by the assistant on **every authoring turn**, and they
outrank its own defaults. Editing this file changes what gets built.

Write rules that are checkable. "Make it nice" is not a rule; "every page's
outermost node is a Group named `Page Root`" is.

Lines marked **(example)** are placeholders showing the shape of a good rule.
They are *not* rules for this project: **ignore every line marked (example)** —
this instruction is addressed to the assistant as much as to you. Replace them
with your own rules, or delete them.

That matters because this file reaches the assistant verbatim. A project created
from a scoping conversation that agreed three pages would otherwise ship
carrying "(example) Do not add a Router; this app is a single page".

## Structure

- (example) Every page's outermost node is a Group named `Page Root`.
- (example) Shared UI goes under `/Components/`; pages go under `/Pages/`.

## Naming

- (example) Component names are Title Case; node labels say what the node is
  *for*, not what type it is.

## Styling

- (example) Never set a raw hex or px value where a design token exists.

## Data

- (example) All reads go through a Query Records node; never fetch in a
  Function node.

## What not to do

- (example) Do not add a Router; this app is a single page.

## Established during scoping

- The look is the toy's (gate 3, https://claude.ai/artifact/JECp3EqL1bi91pkyuJyzHC): background #121317, panels #16181C/#1B1D22, borders #2E323A, text #ECEDEF/#A3A9B4, accent #F2B544, screen blue #6EA8FE, camera amber, Inter and JetBrains Mono; held page by page to it (gate 4)
- Touch targets at least 44 px; real buttons and links
- Times shown as m:ss; source time and the cut video's time never confused: label which
- Nothing about a project is stored in the window: it reads the engine every time

