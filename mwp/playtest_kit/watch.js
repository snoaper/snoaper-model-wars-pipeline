"use strict";
// Runs in every page before the page's own code, and counts what the page draws: its animation frames, and the WebGL draw
// calls and triangles in each. index.js hands it to the browser as text, so it can use nothing from outside itself.
module.exports = function watch(kit) {
  const KEEP = 1800;       // frames: 30 seconds at 60 a second
  const frames = [];       // [when it ended, draw calls, triangles] for each finished frame
  const canvases = [];     // the ones with a WebGL context
  const total = { frames: 0, calls: 0, triangles: 0, uncounted: null };   // uncounted: what draws the page, when that isn't counted
  const began = performance.now();
  let calls = 0;           // so far in the frame being drawn
  let triangles = 0;
  let frameTime = -1;

  const inOneDraw = (mode, count, copies) => {   // TRIANGLES, TRIANGLE_STRIP and TRIANGLE_FAN; lines and points have none
    const n = mode === 4 ? Math.floor(count / 3) : mode === 5 || mode === 6 ? count - 2 : 0;
    return n > 0 && copies > 0 ? n * copies : 0;
  };
  const add = (n) => {
    calls += 1;
    triangles += n;
    total.calls += 1;
    total.triangles += n;
  };
  const many = (mode, counts, from, copies, copiesFrom, draws) => {   // one call that draws a list of things
    let n = 0;
    for (let i = 0; i < draws; i++) n += inOneDraw(mode, counts[from + i], copies ? copies[copiesFrom + i] : 1);
    add(n);
  };
  const wrap = (owner, name, count) => {
    const real = owner && owner[name];
    if (typeof real !== "function") return;
    owner[name] = function (...args) {
      count(...args);
      return real.apply(this, args);
    };
  };

  for (const kind of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
    if (!kind) continue;
    const gl = kind.prototype;
    wrap(gl, "drawArrays", (mode, first, count) => add(inOneDraw(mode, count, 1)));
    wrap(gl, "drawElements", (mode, count) => add(inOneDraw(mode, count, 1)));
    wrap(gl, "drawRangeElements", (mode, start, end, count) => add(inOneDraw(mode, count, 1)));
    wrap(gl, "drawArraysInstanced", (mode, first, count, copies) => add(inOneDraw(mode, count, copies)));
    wrap(gl, "drawElementsInstanced", (mode, count, type, offset, copies) => add(inOneDraw(mode, count, copies)));
    const getExtension = gl.getExtension;
    const done = new WeakSet();
    gl.getExtension = function (name) {
      const ext = getExtension.call(this, name);
      if (ext && !done.has(ext)) {
        done.add(ext);
        wrap(ext, "drawArraysInstancedANGLE", (mode, first, count, copies) => add(inOneDraw(mode, count, copies)));
        wrap(ext, "drawElementsInstancedANGLE", (mode, count, type, offset, copies) => add(inOneDraw(mode, count, copies)));
        wrap(ext, "multiDrawArraysWEBGL", (mode, f, fo, c, co, n) => many(mode, c, co, null, 0, n));
        wrap(ext, "multiDrawElementsWEBGL", (mode, c, co, type, o, oo, n) => many(mode, c, co, null, 0, n));
        wrap(ext, "multiDrawArraysInstancedWEBGL", (mode, f, fo, c, co, i, io, n) => many(mode, c, co, i, io, n));
        wrap(ext, "multiDrawElementsInstancedWEBGL", (mode, c, co, type, o, oo, i, io, n) => many(mode, c, co, i, io, n));
      }
      return ext;
    };
  }
  const getContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind, ...rest) {
    const context = getContext.call(this, kind, ...rest);
    if (context && /webgl/.test(kind) && !canvases.includes(this)) canvases.push(this);
    if (context && kind === "webgpu") total.uncounted = "WebGPU";
    return context;
  };
  const toWorker = HTMLCanvasElement.prototype.transferControlToOffscreen;
  HTMLCanvasElement.prototype.transferControlToOffscreen = function () {
    total.uncounted = "a worker";
    return toWorker.call(this);
  };

  // A frame starts at the first of its callbacks: everything drawn since the one before belongs to that one.
  const requestFrame = window.requestAnimationFrame;
  window.requestAnimationFrame = function (callback) {
    if (typeof callback !== "function") return requestFrame.call(window, callback);   // the browser's own complaint
    return requestFrame.call(window, (time) => {
      if (time !== frameTime) {
        frameTime = time;
        frames.push([performance.now(), calls, triangles]);
        if (frames.length > KEEP) frames.shift();
        calls = triangles = 0;
        total.frames += 1;
      }
      return callback(time);
    });
  };

  // The last ms milliseconds: frames a second, and the work in an average frame that drew something, and in the heaviest.
  kit.read = (ms) => {
    const now = performance.now();
    const recent = frames.filter((f) => f[0] >= now - ms);
    const drew = recent.filter((f) => f[1]);
    const mean = (i) => (drew.length ? Math.round(drew.reduce((sum, f) => sum + f[i], 0) / drew.length) : 0);
    const most = (i) => drew.reduce((top, f) => Math.max(top, f[i]), 0);
    const seconds = recent.length > 1 ? (now - recent[0][0]) / 1000 : Math.min(ms, now - began) / 1000;
    const shown = canvases.filter((c) => c.isConnected).sort((a, b) => b.width * b.height - a.width * a.height)[0];
    return {
      fps: seconds > 0 ? Math.round(((recent.length > 1 ? recent.length - 1 : recent.length) / seconds) * 10) / 10 : 0,
      drawing: { calls: mean(1), triangles: mean(2), mostCalls: most(1), mostTriangles: most(2), frames: drew.length,
        canvas: shown ? shown.width + "x" + shown.height : null, sinceLoading: { ...total } },
    };
  };
};
