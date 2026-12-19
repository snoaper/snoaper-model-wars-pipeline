---
id: site-gravity-fed-planter-3d
category: engineering
title: Gravity-Fed Planter in 3D
round: gravity-fed-planter-3d
wrapper: none
internet: false
source: https://snoaper.uk/model-wars/catalog.json
inputs: index.html, three.module.js, three.core.js, three.license.txt
inputs_sha256: 33f743003a618d19c32c17321eafecb32800cfc049f9b12cdea3d984988df06c
---
Use the supplied 3D starter page (index.html, with the local Three.js library beside it), which shows a 250 mL bottle on a stand, tubing and two empty pots. Build an interactive simulation of the bottle watering both pots by gravity: animate the water level falling, water running through the tubing and each pot filling, with Start and Reset buttons and a time-lapse speed. Treat the bottle as an upright cylinder 7 cm across inside, starting with 250 mL, that drains through a round hole in its base whose diameter the player sets in mm: the flow is 0.61 × the hole's area × √(2gh), with g = 981 cm/s² and h the height of the water above the hole, so it slows as the bottle empties. The water splits equally between the two pots; ignore the tubing's resistance. Show the simulated time and how much water is in the bottle and in each pot, never making or losing any. Set the hole's starting size so that each pot collects 100 mL in 10 simulated minutes. Keep the starter's element ids, and fill in window.modelWars.reset(), which starts again with a full bottle, and window.modelWars.simulate(seconds), which moves the simulation on by that much simulated time and returns {time, bottle, potA, potB}, in seconds and mL. Results are checked automatically for several hole sizes and times, and must be within 1%.

This is an independent Model Wars run. Work only inside the isolated workspace assigned to this run. Use the prompt, the explicitly staged inputs, and the tools permitted for this benchmark. Never search, browse, read, or inspect any host hard drive or other workspace for reference material, assets, code, or prior work. Never seek out an existing implementation, earlier attempt, or another model's output. Do not use prior chats, memory, or connectors as sources. Use the internet for reference material only if this prompt explicitly grants the same access to every competitor. Create the work independently and keep all files and tests inside this workspace. If a necessary input is missing, report the blocker instead of looking elsewhere.
