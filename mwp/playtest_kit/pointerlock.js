"use strict";
// Runs in every page before the page's own code. The headless browser refuses pointer lock, which first-person games
// steer with, so this stands in for it by Chrome's own rules: a click or a key comes first, Escape lets go, and it can't
// be had again at once after that. The promise, events, errors and mouse movement are the ones the page would get on a
// player's Mac. index.js hands it to the browser as text, so it can use nothing from outside itself.
module.exports = function pointerLock(kit) {
  let held = null;            // the element the pointer is locked to
  let place = [0, 0];         // where the pointer was then: while it's locked, its place stays the same
  let last = [0, 0];
  let buttons = 0;
  let escaped = -Infinity;    // when Escape last let go
  let freely = false;         // the page let go by itself, so it can lock again without a click
  const AFTER_ESCAPE_MS = 1250;
  const nextFrame = window.requestAnimationFrame.bind(window);

  const tell = (name) => document.dispatchEvent(new Event(name, { bubbles: true }));
  const move = (dx, dy, keys = {}) => {
    const as = { bubbles: true, cancelable: true, composed: true, view: window, clientX: place[0], clientY: place[1],
      movementX: dx, movementY: dy, buttons, shiftKey: keys.shiftKey, ctrlKey: keys.ctrlKey, altKey: keys.altKey, metaKey: keys.metaKey };
    held.dispatchEvent(new PointerEvent("pointermove", { ...as, pointerId: 1, pointerType: "mouse", isPrimary: true, button: -1 }));
    if (held) held.dispatchEvent(new MouseEvent("mousemove", as));
  };
  const set = (to) => {
    if (!held) place = last;
    held = to;
    tell("pointerlockchange");
  };

  Element.prototype.requestPointerLock = function requestPointerLock() {
    const clicked = navigator.userActivation.isActive;
    return new Promise((done, no) => {
      setTimeout(() => {
        const refuse = (name, why) => {
          tell("pointerlockerror");
          no(new DOMException(why, name));
        };
        if (!this.isConnected) refuse("WrongDocumentError", "The element isn't in the page.");
        else if (!freely && !clicked) refuse("NotAllowedError", "A user gesture is required to request Pointer Lock.");
        else if (!freely && performance.now() - escaped < AFTER_ESCAPE_MS) {
          refuse("SecurityError", "The user has exited the lock before this request was completed.");
        } else {
          set(this);
          done();
        }
      }, 0);
    });
  };
  Document.prototype.exitPointerLock = function exitPointerLock() {
    if (!held) return;
    freely = true;
    setTimeout(() => held && set(null), 0);
  };
  Object.defineProperty(Document.prototype, "pointerLockElement", { configurable: true, enumerable: true, get: () => (held && held.isConnected ? held : null) });

  window.addEventListener("keydown", (e) => {
    if (!held || e.code !== "Escape") return;
    e.preventDefault();       // the browser keeps this one to itself
    e.stopImmediatePropagation();
    escaped = performance.now();
    freely = false;
    set(null);
  }, true);
  // Unlike mousemove, this comes for movement outside the window too. The first of them carries no movement, so they're
  // listened for from the start and not only once the pointer is locked.
  window.addEventListener("pointerrawupdate", (e) => {
    if (held) move(e.movementX, e.movementY, e);
  }, true);
  for (const kind of ["mousemove", "pointermove"]) {
    window.addEventListener(kind, (e) => {
      if (!e.isTrusted) return;
      last = [e.clientX, e.clientY];
      if (held) e.stopImmediatePropagation();   // the page has been told, above
    }, true);
  }
  for (const kind of ["mousedown", "mouseup"]) window.addEventListener(kind, (e) => (buttons = e.buttons), true);

  // Moves the locked mouse by this much, over ms milliseconds. False when the pointer isn't locked.
  kit.turn = (dx, dy, ms) => new Promise((done) => {
    const from = performance.now();
    let sent = [0, 0];
    const part = () => {
      if (!held) return done(false);
      const share = Math.min(1, (performance.now() - from) / ms);
      const now = [Math.round(dx * share), Math.round(dy * share)];
      if (now[0] !== sent[0] || now[1] !== sent[1]) move(now[0] - sent[0], now[1] - sent[1]);
      sent = now;
      if (share < 1) nextFrame(part);
      else done(true);
    };
    part();
  });
};
