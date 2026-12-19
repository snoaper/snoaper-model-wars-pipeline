---
id: site-ball-launcher-physics
category: engineering
title: Ball Launcher Physics
round: ball-launcher-physics
wrapper: none
internet: false
source: https://snoaper.uk/model-wars/catalog.json
inputs: index.html
inputs_sha256: c77f310b412e91ddf67158a2ede6752870a5744e96d65c42f4ca07242b5413bd
---
Use the supplied starter page (index.html), which has a ball, a launcher, a flat floor and controls for the ball's mass (kg), launch angle (degrees), push force (N), push time (s), ball diameter (m) and air resistance (on or off). Add the physics so that pressing Launch flies the ball along its arc, draws its path and shows where it lands, with the landing distance, flight time and highest point. The launcher pushes the ball with the given force for the given time, so it leaves at force × push time ÷ mass, from ground level, with gravity of 9.81 m/s². With air resistance on, a drag force of ½ × 1.225 kg/m³ × 0.47 × the ball's cross-section area × speed² acts against its motion. Keep the starter's element ids, and fill in window.modelWars.launch({mass, angle, force, pushTime, diameter, air}) so it returns {distance, flightTime, maxHeight}, in metres and seconds, from the same simulation the page draws. For example, a 10 kg ball launched at 30° with a push of 200,000 N for 0.01 s, with no air, leaves at 200 m/s and lands about 3,531 m away. Results are checked automatically against the physics, with and without air, and must be within 1%.

This is an independent Model Wars run. Work only inside the isolated workspace assigned to this run. Use the prompt, the explicitly staged inputs, and the tools permitted for this benchmark. Never search, browse, read, or inspect any host hard drive or other workspace for reference material, assets, code, or prior work. Never seek out an existing implementation, earlier attempt, or another model's output. Do not use prior chats, memory, or connectors as sources. Use the internet for reference material only if this prompt explicitly grants the same access to every competitor. Create the work independently and keep all files and tests inside this workspace. If a necessary input is missing, report the blocker instead of looking elsewhere.
