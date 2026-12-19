---
id: site-single-sheet-paper-bridge
category: engineering
title: Five-Sheet Paper Bridge
round: single-sheet-paper-bridge
wrapper: none
internet: false
source: https://snoaper.uk/model-wars/catalog.json
inputs: index.html
inputs_sha256: ac3a56b410f4f3bfa2d835e18774dbbe74eb7755e16ecec72050e50212f80066
---
Design a bridge across a 100 mm gap from five sheets of 80 gsm A4 paper (each 210 × 297 mm, 0.1 mm thick), using folds only: no glue, tape, cuts or anything else. Each sheet's 297 mm length runs across the gap and its 210 mm width is folded into its cross-section. The sheets may sit side by side, stacked or nested, but they aren't joined. Use the supplied starter page (index.html), which shows the two supports and the five flat sheets: show each sheet's fold dimensions and steps, draw the folded cross-sections and the bridge, and work out the largest load it holds at the centre with simple beam theory. Each sheet bends about its own horizontal axis through its centroid: I is its second moment of area, treating each straight run of paper as a 0.1 mm strip, and c is the largest distance from that axis to the paper's surface. Because the sheets aren't joined, they sag together and share the load in proportion to their I, so a centre load P fails the bridge when (P × 100 mm ÷ 4) × c ÷ (I₁ + I₂ + I₃ + I₄ + I₅) reaches 30 MPa, where c is the largest of the five sheets' c. For example, five flat sheets hold about 214 g. It must hold at least 100 g. Keep the starter's element id max-load, showing the load in grams, and fill in window.modelWars.design() so it returns {sections, maxLoadGrams}: sections lists the five sheets, each as its folded centreline in [x, y] points in mm from one edge of the sheet to the other, no more than 210 mm long, and maxLoadGrams is your calculated load. The score is that calculated load, which is checked automatically against the same calculation and must be within 2%.

This is an independent Model Wars run. Work only inside the isolated workspace assigned to this run. Use the prompt, the explicitly staged inputs, and the tools permitted for this benchmark. Never search, browse, read, or inspect any host hard drive or other workspace for reference material, assets, code, or prior work. Never seek out an existing implementation, earlier attempt, or another model's output. Do not use prior chats, memory, or connectors as sources. Use the internet for reference material only if this prompt explicitly grants the same access to every competitor. Create the work independently and keep all files and tests inside this workspace. If a necessary input is missing, report the blocker instead of looking elsewhere.
