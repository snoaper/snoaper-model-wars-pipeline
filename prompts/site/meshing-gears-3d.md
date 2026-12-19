---
id: site-meshing-gears-3d
category: engineering
title: Meshing Gears in 3D
round: meshing-gears-3d
wrapper: none
internet: false
source: https://snoaper.uk/model-wars/catalog.json
inputs: index.html, three.module.js, three.core.js, three.license.txt
inputs_sha256: 21bbb57039c5a0fd08169db993a50c261f6ce8aa9364eb3d974fbac31f0f937d
---
Use the supplied 3D starter page (index.html, with the local Three.js library beside it), which has two plain discs and controls for each gear's tooth count and the driver's speed in rpm. Replace the discs with real external spur gears of module 2 mm (pitch diameter = 2 mm × the number of teeth) whose teeth mesh without passing through each other, and make them turn in the browser: the driven gear turns at the driver's rpm × driver teeth ÷ driven teeth, in the opposite direction. The gear shapes, spacing and motion must update when the controls change, and the page shows the driven gear's speed. Keep the starter's element ids, and fill in window.modelWars.step(seconds), which moves the animation on by that much simulated time, and window.modelWars.state(), which returns {driver: {teeth, angle}, driven: {teeth, angle}, centreDistance} for what is drawn: angles in radians that keep counting without wrapping, positive anticlockwise, and the distance between the gear centres in mm. For example, a 12-tooth driver at 90 rpm turns a 36-tooth gear at 30 rpm the other way, with their centres 48 mm apart. Results are checked automatically for several tooth counts and speeds, and must be within 1%.

This is an independent Model Wars run. Work only inside the isolated workspace assigned to this run. Use the prompt, the explicitly staged inputs, and the tools permitted for this benchmark. Never search, browse, read, or inspect any host hard drive or other workspace for reference material, assets, code, or prior work. Never seek out an existing implementation, earlier attempt, or another model's output. Do not use prior chats, memory, or connectors as sources. Use the internet for reference material only if this prompt explicitly grants the same access to every competitor. Create the work independently and keep all files and tests inside this workspace. If a necessary input is missing, report the blocker instead of looking elsewhere.
