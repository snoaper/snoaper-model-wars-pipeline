# Rounds that ask for a world

How to write a round that gets a game people stop for, and what the pipeline gives each model to build it with. The
first is **Impossible World** (22 December 2026). Every other round runs as it always has.

## Where the ideas come from

[Stefan 3D AI](https://www.youtube.com/@stefan_3d_ai) builds worlds with AI agents live, and puts his "Stream Tests"
and his larger projects online. The framework behind them, as we read it, is mostly decisions made before anyone
builds:

| What he does | What it's for |
|---|---|
| Takes a place everyone knows and changes one fact about it. A surf coast, but the land is a moon and the sea is liquid starlight. | People understand it at once and have never seen it before. |
| Gives the model a painting: "the frame to reach". | There's a picture to hold the work against, not only a list of features. |
| Sets **one rule** that can't be faked. The buggy's sand is really driven on, wheel by wheel. The ice breaks where the body pushes. | The world is simulated where it matters, and playing well means understanding it. |
| Keeps it small and whole: one course or one night, 2 to 10 minutes, with a score and an end. | There's time to make every part good. |
| Asks for a small playable version first, then for improvements until the time is up. | There's always something that works, and the time goes into quality. |
| Has the model write its own player: a script that plays the game. | It's tested by playing, not by reading the code. |
| Fixes two to five yes-or-no questions before the run. | The result is judged on what was asked for. |
| On big projects, gives each team of agents an area with files of its own. One team joins the parts, and a different model reviews them. | Many hands, one world. Nobody marks their own work. |
| Looks at it moving, at the same view before and after each change, and says what wasn't checked. | A still hides most faults, and "it ran" isn't "it looks right". |

## What we do with it

**The prompt** keeps the shape of his and hands over the invention. The model chooses the world, so each result is a
different one, and the prompt says how to choose: a known place with one fact changed, past the first ideas, tried as
rough sketches. It asks for a law of nature that holds everywhere, one to eight players, a whole game in 5 to 10
minutes, and names the five questions it's judged on. In place of his painting, the model writes down the one picture
that would make someone click, and has to reach it.

**The run** gives every model the same things:

- **A team.** The model leads, with up to six helper agents at work at once, and a helper can start helpers of its own.
  All of them are the same model at the same effort, in one sandbox. Their tokens and cost are added to the run's, and
  the card says how many there were ([team.py](../mwp/team.py)).
- **A clock.** Two hours. The model is told when the run ends and that an unfinished one doesn't count.
- **A browser** inside the sandbox, to play its own build in, with two players at once
  ([playtest.py](../mwp/playtest.py)).
- **Rooms**, so that people who open the same link play together: one small script, supplied with the round
  ([rooms.js](../site-worker/starters/rooms.js)). Its other end is part of the website's Worker
  ([UPLOAD.md](UPLOAD.md)).

Two models may build such a round at the same time, when both run on their providers' servers. The cards say so.

## What the first two showed

Both were built at the same time on 22 December 2026, at Max effort, and both passed the round's five multiplayer checks.

| | The Last Wash | SUNDOWN |
|---|---|---|
| Model | GPT-6.2-Sol | Claude Sonnet 5.6 |
| The world | A midnight laundromat whose tiled floor hangs on one bedsheet, so every step and cage sends waves through it | The sun didn't set, it landed. You're a beetle, rolling it up a snowbound valley before it goes out |
| Team | a lead and 7 helpers | a lead and 13 helpers |
| Time | 48 minutes | 1 hour 34 minutes |
| Tokens, and what they'd cost at list price | 60 million, $12.33 | 129 million, $37.92 |
| Weak spots, by its own report | Waves are hard to follow from across the floor; heavy cages are hard to steer at an angle | Its test script wins in under 3 minutes, not 5 to 10; the sunrise is partly staged; the last change to the difficulty wasn't measured |

- **What worked:** rough sketches before choosing, one written plan, an owner for each part, a script that plays the whole
  game, and a reviewer who built none of it.
- **What to ask for more firmly next time:** neither used its two hours, so "for as long as you have time" isn't enough if
  you want them used. And a game's length should be measured, not only asked for.
- **What only people can judge:** neither model could hear its sound, use a real phone or say whether its game is fun.

## Writing another one

The round's entry in the site's catalog asks for what it needs:

```json
"inputs": ["starters/three/three.module.js", "starters/three/three.core.js", "starters/three/three.license.txt",
           "starters/rooms/rooms.js", "starters/rooms/ROOMS.md"],
"run": {"helpers": 6, "minutes": 120, "together": 2, "browser": true, "queue": "by hand"}
```

| `run` | What it does |
|---|---|
| `helpers` | a team: how many helper agents may work at once, 1 to 8. Frontier models only |
| `minutes` | the run's time limit, when it's shorter than the usual one |
| `together` | `2` lets two frontier models build the round at the same time |
| `browser` | `true` gives the run a browser to play its build in |
| `queue` | `"by hand"` keeps model discovery from queueing the round by itself |

A condition this version of the pipeline doesn't know stops the round from being copied, so no model runs it without
something it asks for ([rounds.py](../mwp/rounds.py)).

For the prompt itself:

1. Start with the feeling and the place, in one sentence each. Leave the model free, or change one fact yourself.
2. Name the one rule that must not be faked, and make it something a viewer can test.
3. Say what a whole game is: how long, how it ends, how many play.
4. Say what may not be used, and what is supplied.
5. Ask for a working version early, and for someone who built none of it to list what's weakest.
6. End with a few questions anyone can answer by playing.

Leave out how to build it. The rounds compare what models do with the same freedom.
