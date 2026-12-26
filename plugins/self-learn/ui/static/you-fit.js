// Shows as much of a part of a page as its height holds, and steps through the
// rest with "Earlier" and "Later" and "2 of 5". No folds, no scrolling inside.
//
//   const fitted = SelfLearnFit.fit(region, {at: "first" | "last"});
//   fitted.to("first" | "last"); fitted.stop();
//
// The region needs a height of its own (height or max-height) and is laid out
// as a block. Its contents stay where they are, whole, with their buttons and
// handlers: what is not on the page shown is only hidden. So they may be changed
// or swapped at any time; it measures again then, and when the region's size
// changes, keeping its place. With at: "last" it stays at the end as more comes,
// unless they stepped back.
//
// What fits on a page is never parted. What does not is parted into the things
// in it, then a text at a sentence or line, then at a word, and a word longer
// than a page wherever it must be. In the contents, [data-fit-start] begins a
// page when not everything fits on one, and [data-fit-whole] is parted only when
// no page could hold it.
// What is too wide wraps, the cells of a table too wide even then stand below
// each other, a graphic too large is drawn smaller in its proportions, and a
// height set on something too tall is let go. stop() takes all of it back.
// Without this script everything is shown.
window.SelfLearnFit = (() => {
  "use strict";
  const fitted = new WeakMap();
  const GRAPHIC = "svg, img, canvas, video";
  const CONTROL = "input, textarea, select";
  const LEAST = 48;              // a room lower than this is no page: everything is shown
  const size = text => text.replace(/\s+/g, "").length;

  const sentences = text => (typeof Intl.Segmenter === "function"
    ? [...new Intl.Segmenter(document.documentElement.lang || "en", {granularity: "sentence"}).segment(text)].map(s => s.segment)
    : text.match(/[^.!?\n]*[.!?\n]*\s*/g).filter(Boolean));
  const words = text => text.match(/^\s+|\S+\s*/g) || [];
  function letters(text) {
    const all = [...text], out = [];
    for (let i = 0; i < all.length; i += 16) out.push(all.slice(i, i + 16).join(""));
    return out;
  }

  function fit(region, {at = "first"} = {}) {
    if (fitted.has(region)) fitted.get(region).stop();

    const bar = document.createElement("div");
    bar.className = "fit-bar";
    bar.setAttribute("role", "group");
    bar.setAttribute("aria-label", "Pages");
    const step = (name, by) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "you-act fit-step";
      button.textContent = name;
      button.addEventListener("click", () => { if (button.getAttribute("aria-disabled") !== "true") turn(page + by); });
      return button;
    };
    const earlier = step("Earlier", -1);
    const later = step("Later", 1);
    const count = document.createElement("span");
    count.className = "fit-count";
    bar.append(earlier, count, later);

    // What can be hidden, in order: {node, up (what it is in, that was parted),
    // starts, text (its length)}. And what was done to the page, to take back.
    let atoms = [];
    let pages = [];
    let page = 0;
    // Where they are: the first thing on the page shown, how much of its text
    // stands before it, and how much text in all. Null until they step.
    let place = null;
    let following = at === "last";
    const hidden = new Map();
    let parted = [];
    let looks = [];                // [node, property, value, priority], as it was
    let drawn = [];                // graphics given a viewBox

    function look(node, name, value) {
      looks.push([node, name, node.style.getPropertyValue(name), node.style.getPropertyPriority(name)]);
      node.style.setProperty(name, value, "important");
    }
    // Both ways apart: either may be the page's own, and the short form loses it.
    const WAYS = ["overflow-x", "overflow-y"];
    function hide(node, off) {
      if (off === hidden.has(node)) return;
      if (off) {
        hidden.set(node, [node.style.getPropertyValue("display"), node.style.getPropertyPriority("display")]);
        node.style.setProperty("display", "none", "important");
      } else {
        const was = hidden.get(node);
        hidden.delete(node);
        back(node, "display", ...was);
      }
    }
    function back(node, name, value, how) {
      if (value) node.style.setProperty(name, value, how);
      else node.style.removeProperty(name);
      if (!node.getAttribute("style")) node.removeAttribute("style");
    }
    function restore() {
      for (const node of [...hidden.keys()]) hide(node, false);
      for (const was of looks.reverse()) back(...was);
      looks = [];
      for (const node of drawn) node.removeAttribute("viewBox");
      drawn = [];
      for (const whole of parted) {
        const home = whole.parentNode;
        if (!home) continue;
        whole.replaceWith(whole.textContent);
        home.normalize();
      }
      parted = [];
      bar.remove();
    }

    let spill = 0;                 // what is too wide whatever is done
    const narrow = () => region.scrollWidth <= region.clientWidth + 1 + spill;
    const fits = () => region.scrollHeight <= region.clientHeight + 1 && narrow();
    function room() {
      const css = getComputedStyle(region);
      return {width: region.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight),
              height: region.clientHeight - parseFloat(css.paddingTop) - parseFloat(css.paddingBottom)};
    }
    // How large *node* may be, by how far what is shown is over: what stands
    // around it takes its room too.
    function spare(node) {
      const box = node.getBoundingClientRect();
      return {width: box.width - Math.max(0, region.scrollWidth - region.clientWidth),
              height: box.height - Math.max(0, region.scrollHeight - region.clientHeight)};
    }
    // Draws a graphic within *most*, in its proportions.
    function shrink(node, most) {
      const box = node.getBoundingClientRect();
      const by = Math.min(1, most.width / box.width, most.height / box.height);
      if (!(by < 1) || !box.width) return false;
      if (node.matches("svg") && !node.hasAttribute("viewBox")) {
        node.setAttribute("viewBox", `0 0 ${box.width} ${box.height}`);
        drawn.push(node);
      }
      for (const [name, value] of [["box-sizing", "border-box"], ["min-width", "0"], ["min-height", "0"], ["max-width", "none"], ["max-height", "none"],
        ["width", Math.floor(box.width * by) + "px"], ["height", Math.floor(box.width * by) * box.height / box.width + "px"]]) look(node, name, value);
      return true;
    }
    // Nothing in it scrolls by itself: all of it is stepped through together.
    function open() {
      for (const node of region.querySelectorAll("*")) {
        if (node.matches(CONTROL) || node.scrollHeight <= node.clientHeight && node.scrollWidth <= node.clientWidth) continue;
        const css = getComputedStyle(node);
        if (!/auto|scroll/.test(css.overflowY + css.overflowX)) continue;
        for (const way of WAYS) look(node, way, "visible");
        look(node, "height", "auto");
        look(node, "max-height", "none");
      }
    }
    // Makes what is too wide narrower, one step at a time until it fits.
    function loosen() {
      spill = 0;
      if (narrow()) return;
      const all = () => [...region.querySelectorAll("*")].filter(node => !bar.contains(node));
      look(region, "overflow-wrap", "break-word");
      for (const node of all()) {
        const css = getComputedStyle(node), kept = css.whiteSpace;
        if (css.overflowWrap === "normal") look(node, "overflow-wrap", "break-word");
        if (kept === "nowrap") look(node, "white-space", "normal");
        else if (kept === "pre") look(node, "white-space", "pre-wrap");
      }
      if (narrow()) return;
      const {width} = room();
      for (const node of all()) {
        if (!node.matches(GRAPHIC)) continue;
        let home = node.parentElement;
        while (!home.clientWidth && home !== region) home = home.parentElement;
        const css = getComputedStyle(home);
        shrink(node, {width: Math.min(width, home.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight)), height: Infinity});
      }
      if (narrow()) return;
      for (const table of region.querySelectorAll("table")) {
        if (table.getBoundingClientRect().width <= width + 1) continue;
        for (const node of [table, ...table.querySelectorAll("caption, colgroup, thead, tbody, tfoot, tr, td, th")]) {
          if (getComputedStyle(node).display !== "none") look(node, "display", "block");
        }
      }
      if (narrow()) return;
      look(region, "overflow-wrap", "anywhere");
      const edge = region.getBoundingClientRect().right;
      for (const node of all()) {
        if (narrow()) return;
        if (node.closest("svg") && !node.matches("svg")) continue;
        if (getComputedStyle(node).overflowWrap !== "anywhere") look(node, "overflow-wrap", "anywhere");
        if (node.getBoundingClientRect().right <= edge + 1) continue;
        look(node, "min-width", "0");
        look(node, "max-width", "100%");
        look(node, "box-sizing", "border-box");
      }
      // Nothing made it narrow enough: it is drawn smaller, whole.
      for (const node of region.children) {
        if (narrow()) return;
        const over = Math.max(node.scrollWidth, node.getBoundingClientRect().right - node.getBoundingClientRect().left);
        if (over > width + 1) look(node, "zoom", String(width / over * 0.98));
      }
      spill = Math.max(0, region.scrollWidth - region.clientWidth);
    }
    function show(from, to) {
      const on = new Set();
      for (let i = from; i < to; i += 1) for (const box of atoms[i].up) on.add(box);
      atoms.forEach((atom, i) => {
        hide(atom.node, i < from || i >= to);
        for (const box of atom.up) hide(box, !on.has(box));
      });
    }

    const atom = (node, up, starts) => ({node, up, starts, text: size(node.textContent)});
    function pieces(texts, up, starts) {
      return texts.map((text, i) => {
        const span = document.createElement("span");
        span.textContent = text;
        return atom(span, up, starts && i === 0);
      });
    }
    // The things in *box*; a bare text becomes one span, so it can be hidden.
    function inside(box, up, starts) {
      const out = [];
      for (const node of [...box.childNodes]) {
        if (node === bar) continue;
        if (node.nodeType === Node.TEXT_NODE) {
          const kept = getComputedStyle(box).whiteSpaceCollapse || getComputedStyle(box).whiteSpace;
          if (!node.data.trim() && !/preserve|pre/.test(kept)) continue;
          const span = document.createElement("span");
          node.replaceWith(span);
          span.append(node);
          parted.push(span);
          out.push(atom(span, up, false));
          out[out.length - 1].bare = sentences;
        } else if (node.nodeType === Node.ELEMENT_NODE) {
          out.push(atom(node, up, node.hasAttribute("data-fit-start")));
        }
      }
      if (starts && out.length) out[0].starts = true;
      return out;
    }
    // Atom *i* as the smaller things it is made of, or false when it is one.
    function part(i) {
      const {node, up, starts, bare} = atoms[i];
      let made;
      if (bare) {
        let texts = [], next = null;
        for (const [cut, then] of [[sentences, words], [words, letters], [letters, null]].slice(bare === sentences ? 0 : bare === words ? 1 : 2)) {
          texts = cut(node.textContent);
          next = then;
          if (texts.length > 1) break;
        }
        if (texts.length < 2) return false;
        made = pieces(texts, [...up, node], starts);
        made.forEach(m => { if (next) m.bare = next; });
        node.replaceChildren(...made.map(m => m.node));
      } else {
        if (node.matches(GRAPHIC) || node.matches(CONTROL)) return false;
        made = inside(node, [...up, node], starts);
        if (!made.length) return false;
      }
      hide(node, false);
      atoms.splice(i, 1, ...made);
      return true;
    }

    // The end of the longest page from *from* on.
    function longest(from) {
      let stop = from + 1;
      while (stop < atoms.length && !atoms[stop].starts) stop += 1;
      let low = from, high = stop;
      while (low < high) {
        const mid = Math.ceil((low + high) / 2);
        show(from, mid);
        if (fits()) low = mid;
        else high = mid - 1;
      }
      return [low, stop];
    }
    function alone(i) {
      show(i, i + 1);
      return fits();
    }

    // Atom *i* stands alone and is too large: what can be done short of parting it.
    function ease(i) {
      const {node, bare} = atoms[i];
      if (bare || node.nodeType !== Node.ELEMENT_NODE) return false;
      const most = room();
      if (node.matches(GRAPHIC)) {
        // The space around it goes before it becomes too small to make out.
        if (Math.min(spare(node).height, spare(node).width) < LEAST * 2) {
          for (const box of atoms[i].up) for (const name of ["padding", "margin", "min-height"]) look(box, name, "0");
        }
        return shrink(node, spare(node));
      }
      if (node.matches(CONTROL)) {
        look(node, "box-sizing", "border-box");
        look(node, "max-height", Math.floor(most.height) + "px");
        return true;
      }
      look(node, "height", "auto");
      look(node, "min-height", "0");
      look(node, "max-height", "none");
      for (const way of WAYS) look(node, way, "visible");
      // Graphics are drawn smaller only as far as what stands with them leaves room.
      const graphics = [...node.querySelectorAll(GRAPHIC)].filter(g => !g.parentNode.closest("svg"));
      if (graphics.length === 1) {
        const left = spare(graphics[0]);
        if (left.height > graphics[0].getBoundingClientRect().height / 3) shrink(graphics[0], left);
      }
      return true;
    }

    function measure() {
      restore();
      pages = [];
      atoms = [];
      // Only of a part that clips does the browser count the padding below the
      // text, where the buttons stand, as height that is taken.
      const was = WAYS.map(way => [way, region.style.getPropertyValue(way), region.style.getPropertyPriority(way)]);
      for (const way of WAYS) region.style.setProperty(way, "hidden", "important");
      lay();
      for (const way of was) back(region, ...way);
    }
    function lay() {
      open();
      loosen();
      if (fits() || room().height < LEAST) return;
      region.append(bar);
      count.textContent = "88 of 88";
      if (getComputedStyle(region).position === "static") look(region, "position", "relative");
      const under = parseFloat(getComputedStyle(region).paddingBottom) || 0;
      Object.assign(bar.style, {position: "absolute", insetInline: getComputedStyle(region).paddingInlineStart, bottom: under + "px"});
      look(region, "padding-bottom", under + bar.offsetHeight + 8 + "px");
      if (room().height < LEAST) { restore(); return; }

      atoms = inside(region, [], false);
      for (let i = 0; i < atoms.length; i += 1) {
        // A page is to begin inside it: part it down to that.
        while (!atoms[i].bare && atoms[i].node.querySelector("[data-fit-start]") && part(i));
      }
      const eased = new Set();
      for (let from = 0; from < atoms.length;) {
        let [to, stop] = longest(from);
        while (to < stop && !(to > from && alone(to))) {
          if (!alone(to) && !eased.has(atoms[to].node)) {
            eased.add(atoms[to].node);
            hide(atoms[to].node, false);
            if (ease(to)) { [to, stop] = longest(from); continue; }
          }
          if (!part(to)) {
            // One thing that nothing above makes fit: all of it, drawn smaller.
            const {node} = atoms[to];
            for (let by = 1, n = 0; n < 6 && !alone(to); n += 1) {
              const box = node.getBoundingClientRect(), left = spare(node);
              by *= Math.max(0.2, Math.min(left.width / (box.width || 1), left.height / (box.height || 1)) * 0.98);
              look(node, "zoom", String(by));
            }
            if (to === from) to += 1;
            break;
          }
          [to, stop] = longest(from);
        }
        pages.push([from, to]);
        from = to;
      }
      if (pages.length < 2) {
        // All of it fits after all: nothing to step to.
        for (const node of [...hidden.keys()]) hide(node, false);
        bar.remove();
        pages = [];
        return;
      }
      page = following ? pages.length - 1 : where();
      draw();
    }
    // The page that holds the place they were at.
    function where() {
      if (!place) return 0;
      const {node, before, text} = place;
      let found = -1, inNode = 0, inAll = 0, byText = 0;
      pages.forEach(([from, to], i) => {
        if (inAll <= text) byText = i;
        for (let a = from; a < to; a += 1) {
          const it = atoms[a];
          if (it.up.includes(node)) {
            if (inNode <= before) found = i;
            inNode += it.text;
          } else if (found < 0 && it.node.contains(node)) found = i;
          inAll += it.text;
        }
      });
      return found < 0 ? byText : found;
    }
    // The page's first thing of their own, not a span of ours.
    function here() {
      const first = pages[page][0], it = atoms[first];
      const ours = node => parted.some(span => span.contains(node));
      const node = ours(it.node) ? it.up.filter(box => !ours(box)).pop() || region : it.node;
      const text = atoms.slice(0, first).reduce((sum, a) => sum + a.text, 0);
      const before = atoms.slice(0, first).filter(a => a.up.includes(node)).reduce((sum, a) => sum + a.text, 0);
      return {node, before, text};
    }
    function draw() {
      if (!pages.length) return;
      const [from, to] = pages[page];
      show(from, to);
      count.textContent = page + 1 + " of " + pages.length;
      earlier.setAttribute("aria-disabled", String(page === 0));
      later.setAttribute("aria-disabled", String(page === pages.length - 1));
    }
    function turn(to) {
      if (!pages.length) return;
      page = Math.max(0, Math.min(pages.length - 1, to));
      following = at === "last" && page === pages.length - 1;
      place = here();
      draw();
      watch.takeRecords();
    }

    // Measured once for all that changed since the last picture, and less often
    // when measuring takes long, so a reply streaming in never stalls the page.
    let due = 0;
    let rest = null;
    let cost = 0;
    function again() {
      if (due || rest) return;
      due = requestAnimationFrame(() => {
        due = 0;
        now();
        if (cost > 25) rest = setTimeout(() => { rest = null; if (missed) again(); missed = false; }, cost * 3);
      });
    }
    let missed = false;
    function now() {
      const began = performance.now();
      const held = region.contains(document.activeElement) ? document.activeElement : null;
      measure();
      if (held && held.getClientRects().length && document.activeElement !== held) held.focus({preventScroll: true});
      watch.takeRecords();
      cost = performance.now() - began;
    }
    const changed = () => { if (rest) missed = true; again(); };
    const watch = new MutationObserver(changed);
    watch.observe(region, {childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ["hidden", "class"]});
    const shape = new ResizeObserver(changed);
    shape.observe(region, {box: "border-box"});
    region.addEventListener("load", changed, true);  // a picture that came later
    if (document.fonts && document.fonts.status !== "loaded") document.fonts.ready.then(() => { if (fitted.get(region) === handle) changed(); });

    const handle = {
      to(where) {
        now();
        turn(where === "last" ? pages.length - 1 : 0);
        following = where === "last" && at === "last";
        if (!pages.length) place = null;
      },
      stop() {
        watch.disconnect();
        shape.disconnect();
        region.removeEventListener("load", changed, true);
        cancelAnimationFrame(due);
        clearTimeout(rest);
        restore();
        if (fitted.get(region) === handle) fitted.delete(region);
      },
    };
    fitted.set(region, handle);
    now();
    return handle;
  }
  return {fit};
})();
