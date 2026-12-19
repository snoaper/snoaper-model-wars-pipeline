---
id: site-single-sheet-paper-bridge
category: engineering
title: Single-Sheet Paper Bridge
round: single-sheet-paper-bridge
wrapper: none
internet: false
source: https://snoaper.uk/model-wars/catalog.json
inputs: index.html
inputs_sha256: abfbc5752402fd18a58ef45b75dea5d81600da38c2c7228cf0c0bd1cfe144dab
---
Design a bridge across a 200 mm gap from one sheet of 80 gsm A4 paper (210 × 297 mm, 0.1 mm thick), using folds only, with the sheet's 297 mm length across the gap and its 210 mm width folded into the cross-section. Use the supplied starter page (index.html), which shows the two supports and the flat sheet: show the fold dimensions and steps, draw the folded cross-section and the bridge, and work out the largest load it holds at the centre with simple beam theory. A centre load P on the 200 mm span bends it with a moment of P × 200 mm ÷ 4, and the paper fails when that moment × c ÷ I reaches 30 MPa: I is the cross-section's second moment of area about its horizontal axis through the centroid, treating each straight run of paper as a 0.1 mm strip, and c is the largest distance from that axis to the paper's surface. It must hold at least 100 g. Keep the starter's element id max-load, showing the load in grams, and fill in window.modelWars.design() so it returns {section, maxLoadGrams}: section is the folded paper's centreline as [x, y] points in mm from one edge of the sheet to the other, no more than 210 mm long, and maxLoadGrams is your calculated load. The score is that calculated load, which is checked automatically against the same calculation and must be within 2%.

This is an independent Model Wars run. Work only inside the isolated workspace assigned to this run. Use the prompt, the explicitly staged inputs, and the tools permitted for this benchmark. Never search, browse, read, or inspect any host hard drive or other workspace for reference material, assets, code, or prior work. Never seek out an existing implementation, earlier attempt, or another model's output. Do not use prior chats, memory, or connectors as sources. Use the internet for reference material only if this prompt explicitly grants the same access to every competitor. Create the work independently and keep all files and tests inside this workspace. If a necessary input is missing, report the blocker instead of looking elsewhere.
