# playtest: play your build while you work on it

A browser that draws WebGL without a screen or a GPU (its sound is off), and a test server with rooms for several players.
Both are part of this run, and neither reaches the internet.

## Look at it

    playtest look                                     # index.html after 2 seconds
    playtest look --keys "KeyW 2s, Space" --film 4    # play it, and film what happens
    playtest look --players 2 --keys1 "KeyW 2s" --keys2 "KeyA 1s, click 640 360"
    playtest look "index.html?level=3" --size 390x844 --wait 5

It prints where the pictures are (in $TMPDIR/shots, never in your workspace), what each frame draws, and every problem:
console errors, errors in the page, failed requests, and requests to other sites, which a build can't make. View the
pictures with your image tool: the shell's open command can't show anything here. It ends with code 1 when there was a
problem, and always within 2 minutes of its turn.

    --players N       N players (up to 8), each with a page and storage of their own, together in a new room
    --keys "..."      what every player does; --keys1 to --keys8 are for one player only
    --film S          one picture of 12 moments over S seconds, from when the keys start: use it for anything that moves,
                      with a short time (0.5) for a fast movement
    --wait S          how long the page runs before the keys, the film and the picture (2)
    --size WxH        the size of the page (1280x720)
    --room CODE       a room of your choice
    --file            open the file itself (file://), as someone who downloaded the build would
    --log             print the page's other console messages as well

Keys have the names that KeyboardEvent.code gives them. Things to do have commas between them:

    KeyW 2s               hold W for 2 seconds           Space             a tap
    KeyW+ShiftLeft 1s     both together                  wait 0.5s         nothing, for half a second
    click 640 360         also rightclick and move       click 640 360 1s  hold the button for a second
    click                 where the mouse is             turn 300 0 1s     look right with the pointer locked
    drag 600 300 700 300  with the button down           scroll 200        turn the wheel down
    type Ada              into the field in use

## Scripts of your own

Save a script in $TMPDIR, so it isn't published with your build, and run it with node, for example node $TMPDIR/test.cjs:

    const { open } = require("playtest");
    (async () => {
      const game = await open({ players: 2 });
      try {
        await game.keys("KeyW 1s, Space", 0);          // players count from 0 in scripts
        const [one, two] = game.pages;                 // a Playwright page for each player
        console.log(await two.evaluate(() => document.title), await two.locator("#score").textContent());
        console.log(await game.shot("after-the-jump", 1));               // the picture's path, for your image tool
        const film = game.film({ seconds: 3, frames: 12 }, 0);           // film while you play
        await game.keys("KeyD 1s", 0);
        console.log(await film);                                         // the film's path
        console.log(await game.fps(0), await game.drawing(0), game.problems());
      } finally {
        await game.close();                            // always, or the browser stays open for others to wait for
      }
    })();

open() takes page, players, size, room, file and limit: the seconds before the browser is closed whatever happens (300,
at most 900). room: false opens several players without a room code. It gives pages, urls, room, server, log, shot(name, i),
film({ seconds, frames, name }, i), keys("...", i), join(), problems(), fps(i), drawing(i) and close(). join() brings in one
more player, late, and gives their number; pages[0].close() is the first one leaving. In an .mjs script, use
createRequire(import.meta.url)("playtest") from node:module. require("playwright-core") works too, for its types and errors.

## What to know

- The server is shared by everyone in the run. look and open() start it when it's needed; playtest serve prints its address,
  and playtest stop stops it. It has your workspace at /build/ and $TMPDIR at /tmp/, for test pages you don't want published.
- It answers as the site where people will play answers: the build sits in a folder, so an address that starts with / misses
  it, and a file's name must match exactly, capitals too. Reload a page and it gets your latest files: nothing is cached.
- Any address that ends in _rooms/CODE is a room, with the site's rules and limits. Players opened together get a new room by
  ?room=CODE in the address, and pages with the same code share a room, whoever opened them. A page opened without a code
  plays in the public room, kept here to the players of that look.
- Pointer lock works as it does in Chrome: a page can have it after a click or a key, and Escape ends it. So for a
  first-person game: click, turn 300 0 0.5s, KeyW 1s, click.
- There's no GPU. A rich scene can run at a few frames a second here and at 60 on a player's Mac, so judge the looks, the
  controls and the faults, and judge weight by the drawing numbers. Move things by time passed, not by frames, and slow
  frames won't change how your game plays. A smaller --size draws faster. WebGL works; WebGPU has no adapter here.
- Two browsers can be open at once in a run. A third waits its turn, for up to 3 minutes, and says so.
