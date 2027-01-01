// ResizeObserver for trusted pages. scripts/build-live inserts this file into live/session.js, where
// layout is known, so every notification reports the boxes of the frame it belongs to.
//
// A frame is a 16 ms timer on the page's virtual clock. Animation frame callbacks due at the same
// time run first, so a change they make is reported in that frame. A frame delivers only boxes whose
// size changed since their last report, and it keeps its timer only while some observer has a target.
const RESIZE_BOXES = ['content-box', 'border-box', 'device-pixel-content-box'];
const RESIZE_TARGET_LIMIT = 4096; // Observed elements across all observers.
const RESIZE_ROUNDS = 16; // Rounds of callbacks in one frame. Past this, the rest wait for the next frame.
const resizeWatch = new Map(); // ResizeObserver -> { callback, targets: Map<Element, { box, last }> }
const resizeActive = new Set(); // Observers with at least one target.
let resizeTargets = 0, resizeTimer = 0, resizeDue = 0;

const watchOf = observer => {
  const watch = resizeWatch.get(observer);
  if (!watch) throw new TypeError('Illegal invocation');
  return watch;
};
const checkElement = target => {
  if (!(target instanceof Element)) throw new TypeError('Expected an Element');
  idOf(target);
};
/** The boxes of an element: its content box from the padding box's top left, and its border box size. */
function resizeBox(element) {
  const found = layOut().get(idOf(element));
  if (!found) return { content: [0, 0, 0, 0], border: [0, 0] }; // Not rendered, so it has no size.
  return { content: found.content ?? [0, 0, found.width, found.height], border: [found.width, found.height] };
}
// The page has a device pixel ratio of 1, so device pixels and CSS pixels agree.
const resizeSize = (box, mode) => mode === 'border-box' ? box.border : box.content.slice(2);

class ResizeObserverEntry {
  constructor(target, box) {
    const [x, y, width, height] = box.content;
    this.target = target;
    this.contentRect = new DOMRect(x, y, width, height);
    this.contentBoxSize = [{ inlineSize: width, blockSize: height }];
    this.borderBoxSize = [{ inlineSize: box.border[0], blockSize: box.border[1] }];
    this.devicePixelContentBoxSize = [{ inlineSize: width, blockSize: height }];
  }
}

function scheduleResizeFrame(delay) {
  if (resizeActive.size && !timers.has(resizeTimer)) {
    resizeDue = clock + delay;
    resizeTimer = addTimer(resizeFrame, delay, [], false);
  }
}

function resizeFrame() {
  // A timer due at or before this frame came from an animation frame callback or a zero-delay timer
  // queued for the same frame. Let those run first, then come back in the same frame.
  for (const timer of timers.values()) {
    if (timer.due <= resizeDue && timer.callback !== resizeFrame) return scheduleResizeFrame(0);
  }
  deliverResizes();
  scheduleResizeFrame(16);
}

function deliverResizes() {
  for (let round = 0; ; round++) {
    const batches = [];
    for (const observer of resizeActive) {
      const { callback, targets } = resizeWatch.get(observer);
      const entries = [];
      for (const [target, watch] of targets) {
        const box = resizeBox(target), size = resizeSize(box, watch.box);
        if (watch.last && watch.last[0] === size[0] && watch.last[1] === size[1]) continue;
        watch.last = size;
        entries.push(new ResizeObserverEntry(target, box));
      }
      if (entries.length) batches.push({ observer, callback, entries });
    }
    if (!batches.length) return;
    if (round === RESIZE_ROUNDS) {
      report(new Error('ResizeObserver loop completed with undelivered notifications.'));
      return;
    }
    for (const { observer, callback, entries } of batches) {
      if (!resizeActive.has(observer)) continue; // Disconnected by an earlier callback in this frame.
      try { callback.call(observer, entries, observer); } catch (e) { report(e); }
      settle();
    }
  }
}

class ResizeObserver {
  constructor(callback) {
    if (typeof callback !== 'function') throw new TypeError('ResizeObserver callback must be a function');
    resizeWatch.set(this, { callback, targets: new Map() });
  }
  observe(target, options) {
    checkElement(target);
    const box = options?.box ?? 'content-box';
    if (!RESIZE_BOXES.includes(box)) throw new TypeError(`Invalid box: ${box}`);
    const watch = watchOf(this), known = watch.targets.get(target);
    if (!known) {
      if (resizeTargets >= RESIZE_TARGET_LIMIT) throw new DOMException('Too many observed elements', 'QuotaExceededError');
      resizeTargets++;
      watch.targets.set(target, { box, last: null });
    } else if (known.box !== box) {
      Object.assign(known, { box, last: null });
    }
    resizeActive.add(this);
    scheduleResizeFrame(16);
  }
  unobserve(target) {
    checkElement(target);
    const watch = watchOf(this);
    if (watch.targets.delete(target)) resizeTargets--;
    if (!watch.targets.size) resizeActive.delete(this);
  }
  disconnect() {
    const watch = watchOf(this);
    resizeTargets -= watch.targets.size;
    watch.targets.clear();
    resizeActive.delete(this);
  }
}
