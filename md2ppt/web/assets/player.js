(() => {
  "use strict";

  const revealRoot = document.getElementById("reveal");
  const slidesRoot = revealRoot?.querySelector(".slides");
  const status = document.getElementById("player-status");

  function watchForChanges() {
    const revisionMeta = document.querySelector('meta[name="md2ppt-revision"]');
    if (!revisionMeta) return;
    const pageRevision = Number(revisionMeta.content);

    async function poll() {
      try {
        const response = await fetch("/__reload", { cache: "no-store" });
        if (response.ok) {
          const state = await response.json();
          if (Number(state.revision) !== pageRevision) {
            window.location.reload();
            return;
          }
        }
      } catch {
        // A temporary network error should not stop subsequent checks.
      }
      window.setTimeout(poll, 800);
    }

    window.setTimeout(poll, 800);
  }

  watchForChanges();

  // Light is the default so a projector setup never flips with the OS theme.
  // The choice is shared with the speaker view and its previews (same origin).
  const colorSchemeKey = "md2ppt-color-scheme";

  function readColorScheme() {
    try {
      return window.localStorage.getItem(colorSchemeKey) === "dark" ? "dark" : "light";
    } catch {
      return document.documentElement.dataset.colorScheme === "dark" ? "dark" : "light";
    }
  }

  function applyColorScheme(scheme) {
    if (scheme === "dark") document.documentElement.dataset.colorScheme = "dark";
    else delete document.documentElement.dataset.colorScheme;
  }

  function toggleColorScheme() {
    const next = readColorScheme() === "dark" ? "light" : "dark";
    applyColorScheme(next);
    try {
      window.localStorage.setItem(colorSchemeKey, next);
    } catch {
      // Storage can be unavailable (privacy mode); the toggle still applies here.
    }
    if (status) status.textContent = next === "dark" ? "다크 모드" : "라이트 모드";
  }

  applyColorScheme(readColorScheme());
  window.addEventListener("storage", (event) => {
    if (event.key === colorSchemeKey) applyColorScheme(readColorScheme());
  });

  if (!revealRoot || !slidesRoot) return;

  async function copyCode(text, button) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      const field = document.createElement("textarea");
      field.className = "sr-only";
      field.value = text;
      field.readOnly = true;
      document.body.append(field);
      field.select();
      try {
        return document.execCommand("copy");
      } catch {
        return false;
      } finally {
        field.remove();
        button.focus({ preventScroll: true });
      }
    }
  }

  for (const button of slidesRoot.querySelectorAll(".copy-code")) {
    const statusText = button.querySelector(".copy-status");
    const code = button.closest(".code-window").querySelector("code");
    let reset;
    button.addEventListener("click", async () => {
      const copied = await copyCode(code.textContent, button);
      const message = copied ? "복사됨" : "복사 실패";
      button.dataset.state = copied ? "copied" : "failed";
      button.title = message;
      if (statusText) statusText.textContent = message;
      window.clearTimeout(reset);
      reset = window.setTimeout(() => {
        delete button.dataset.state;
        button.title = "복사";
        if (statusText) statusText.textContent = "";
      }, 1800);
    });
  }

  const slides = Array.from(slidesRoot.querySelectorAll("section.slide"));
  const receiverView = new URLSearchParams(window.location.search).has("receiver");
  if (receiverView) document.body.classList.add("notes-receiver");

  function stageDimension(name, fallback) {
    const value = getComputedStyle(revealRoot).getPropertyValue(name).trim();
    const match = value.match(/^(\d+(?:\.\d+)?|\.\d+)px$/i);
    const parsed = match ? Number(match[1]) : NaN;
    return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
  }

  function normalizeLocation() {
    const total = Math.max(1, slides.length);
    const hash = window.location.hash;
    const legacy = hash.match(/^#slide=(\d+)$/i);
    const current = hash.match(/^#\/?slide-(\d+)$/i);
    if (/^#\/\d+(?:\/\d+)?$/.test(hash)) return;
    const number = legacy ? Number(legacy[1]) : current ? Number(current[1]) : 1;
    const safeNumber = Math.max(1, Math.min(total, Number.isFinite(number) ? number : 1));
    const canonicalHash = `#/slide-${safeNumber}`;

    if (hash !== canonicalHash) {
      const url = `${window.location.pathname}${window.location.search}${canonicalHash}`;
      window.history.replaceState(window.history.state, "", url);
    }
  }

  normalizeLocation();

  function isInteractiveTarget(target) {
    return target instanceof Element && Boolean(
      target.closest("a, button, input, textarea, select, [contenteditable='true'], [role='textbox']"),
    );
  }

  function isTextEntryTarget(target) {
    return target instanceof Element && Boolean(
      target.closest("input, textarea, [contenteditable='true'], [role='textbox']"),
    );
  }

  function keyboardAllowed(event) {
    return !isInteractiveTarget(event?.target) && !isInteractiveTarget(document.activeElement);
  }

  let revealReady = false;
  const pendingRevealActions = [];

  function whenRevealReady(action) {
    if (revealReady) action();
    else pendingRevealActions.push(action);
  }

  function navigateReveal(direction) {
    whenRevealReady(() => {
      const navigate = direction > 0 ? window.Reveal?.next : window.Reveal?.prev;
      if (typeof navigate === "function") navigate({ skipFragments: true });
    });
  }

  function navigateDirection(direction) {
    whenRevealReady(() => {
      const reveal = window.Reveal;
      // Reveal's up and down are the presentation's horizontal axis.
      if (reveal.isOverview() || direction === "left" || direction === "right") {
        reveal[direction]();
      } else if (direction === "up") {
        reveal.prev();
      } else {
        const { down, right } = reveal.availableRoutes(true);
        if (down) reveal.down();
        else if (right) reveal.slide(reveal.getIndices().h + 1, 0);
      }
    });
  }

  function flushPendingRevealActions() {
    revealReady = true;
    while (pendingRevealActions.length) pendingRevealActions.shift()();
  }

  async function toggleFullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await revealRoot.requestFullscreen();
    } catch (error) {
      console.warn("Could not toggle fullscreen", error);
    }
  }

  function openSpeakerView() {
    if (!revealReady) {
      whenRevealReady(openSpeakerView);
      return;
    }
    const notesPlugin = window.Reveal?.getPlugin("notes");
    if (typeof notesPlugin?.open === "function") {
      try {
        notesPlugin.open();
      } catch (error) {
        console.warn("Could not open speaker view", error);
      }
    }
  }

  document.addEventListener("keydown", (event) => {
    if (
      event.altKey || event.ctrlKey || event.metaKey
      || isTextEntryTarget(event.target)
      || isTextEntryTarget(document.activeElement)
    ) return;
    const key = event.key?.toLowerCase();
    if (key === "f") {
      event.preventDefault();
      event.stopImmediatePropagation();
      void toggleFullscreen();
    } else if (key === "s") {
      event.preventDefault();
      event.stopImmediatePropagation();
      openSpeakerView();
    } else if (key === "d" && !event.shiftKey) {
      event.preventDefault();
      event.stopImmediatePropagation();
      toggleColorScheme();
    } else if (keyboardAllowed(event)) {
      const directions = {
        arrowleft: "up", arrowright: "down", arrowup: "left", arrowdown: "right",
      };
      const direction = directions[key];
      if (direction && !event.shiftKey) {
        event.preventDefault();
        event.stopImmediatePropagation();
        navigateDirection(direction);
      } else if (!revealReady) {
        const previous = key === "arrowleft" || key === "arrowup" || key === "pageup"
          || (key === " " && event.shiftKey);
        const next = key === "arrowright" || key === "arrowdown" || key === "pagedown"
          || (key === " " && !event.shiftKey);
        if (previous || next) {
          event.preventDefault();
          event.stopImmediatePropagation();
          navigateReveal(previous ? -1 : 1);
        }
      }
    }
  }, true);

  // Reveal's horizontal stacks represent chapters; transpose touch navigation
  // so horizontal swipes follow the same slide order as the arrow keys.
  let touchStart = null;
  revealRoot.addEventListener("touchstart", (event) => {
    if (event.touches.length !== 1 || isInteractiveTarget(event.target)) {
      touchStart = null;
      return;
    }
    touchStart = { x: event.touches[0].clientX, y: event.touches[0].clientY };
  }, { passive: true });
  revealRoot.addEventListener("touchend", (event) => {
    if (!touchStart || event.changedTouches.length !== 1 || event.touches.length) {
      touchStart = null;
      return;
    }
    const dx = event.changedTouches[0].clientX - touchStart.x;
    const dy = event.changedTouches[0].clientY - touchStart.y;
    touchStart = null;
    if (Math.max(Math.abs(dx), Math.abs(dy)) < 40) return;
    const direction = Math.abs(dx) > Math.abs(dy)
      ? (dx < 0 ? "down" : "up")
      : (dy < 0 ? "right" : "left");
    navigateDirection(direction);
  }, { passive: true });
  revealRoot.addEventListener("touchcancel", () => { touchStart = null; }, { passive: true });

  revealRoot.addEventListener("wheel", (event) => {
    if (event.ctrlKey || event.deltaY === 0) return;
    event.preventDefault();
    navigateReveal(Math.sign(event.deltaY));
  }, { passive: false });

  document.addEventListener("mousedown", (event) => {
    if (event.button === 1) event.preventDefault();
  }, true);
  document.addEventListener("auxclick", (event) => {
    if (event.button !== 1) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    whenRevealReady(() => window.Reveal?.toggleOverview());
  }, true);

  function slideOverflows(slide) {
    const frame = slide.querySelector(".slide-inner, .toc-content, .cover-content");
    if (frame && frame.scrollHeight > frame.clientHeight + 2) return true;
    const regions = slide.querySelectorAll(".placeholder, .table-scroll, .code-window, pre.code, .toc-content nav");
    return Array.from(regions).some((region) =>
      region.scrollHeight > region.clientHeight + 2 || region.scrollWidth > region.clientWidth + 2,
    );
  }

  function fitSlide(slide) {
    if (!slide || !slide.isConnected || slide.getClientRects().length === 0) return;
    slide.style.setProperty("--fit-scale", "1");
    if (!slideOverflows(slide)) return;

    let low = 0.25;
    let high = 1;
    slide.style.setProperty("--fit-scale", String(low));
    if (slideOverflows(slide)) return;

    for (let attempt = 0; attempt < 7; attempt += 1) {
      const middle = (low + high) / 2;
      slide.style.setProperty("--fit-scale", String(middle));
      if (slideOverflows(slide)) high = middle;
      else low = middle;
    }
    slide.style.setProperty("--fit-scale", String(low));
  }

  let fitFrame = 0;
  function scheduleFit() {
    cancelAnimationFrame(fitFrame);
    fitFrame = requestAnimationFrame(() => {
      fitFrame = requestAnimationFrame(() => {
        fitSlide(window.Reveal?.getCurrentSlide());
      });
    });
  }

  // Reveal 6 positions top-level slides on X and nested slides on Y in
  // overview. Transpose those positions without replacing its overview UI.
  function transposeOverview() {
    if (!window.Reveal?.isOverview()) return;
    const { width, height } = window.Reveal.getComputedSlideSize();
    const stepX = width + 70;
    const stepY = height + 70;
    const horizontal = window.Reveal.getHorizontalSlides();
    const backgrounds = window.Reveal.getBackgroundsElement();
    const place = (element, x, y) => {
      element?.style.setProperty("transform", `translate3d(${x}px, ${y}px, 0)`, "important");
    };
    horizontal.forEach((section, h) => {
      place(section, 0, h * stepY);
      Array.from(section.children).filter((child) => child.tagName === "SECTION")
        .forEach((slide, v) => place(slide, v * stepX, 0));
    });
    Array.from(backgrounds.children).forEach((background, h) => {
      place(background, 0, h * stepY);
      Array.from(background.children).filter((child) => child.classList.contains("slide-background"))
        .forEach((slide, v) => place(slide, v * stepX, 0));
    });
    const { h, v } = window.Reveal.getIndices();
    const transform = slidesRoot.style.transform
      .replace(/translateX\([^)]*\)/, `translateX(${-v * stepX}px)`)
      .replace(/translateY\([^)]*\)/, `translateY(${-h * stepY}px)`);
    slidesRoot.style.transform = transform;
  }

  let overviewFrame = 0;
  function scheduleOverviewLayout() {
    cancelAnimationFrame(overviewFrame);
    overviewFrame = requestAnimationFrame(transposeOverview);
  }

  function clearOverviewLayout() {
    cancelAnimationFrame(overviewFrame);
    slidesRoot.querySelectorAll("section, .slide-background").forEach((element) => {
      if (element.style.getPropertyPriority("transform") === "important") {
        element.style.removeProperty("transform");
      }
    });
  }

  function announceSlide(event) {
    const currentSlide = window.Reveal.getCurrentSlide();
    const slideNumber = Number(currentSlide?.dataset.slideNumber) || slides.indexOf(currentSlide) + 1;
    if (status) status.textContent = `슬라이드 ${slideNumber} / ${slides.length}`;
    scheduleFit();
  }

  async function startPresentation() {
    if (!window.Reveal || !window.RevealNotes) {
      if (status) status.textContent = "Reveal.js 리소스를 불러오지 못했습니다. 서버 설치 파일을 확인하세요.";
      return;
    }

    const config = {
      width: stageDimension("--stage-width", 1280),
      height: stageDimension("--stage-height", 720),
      controls: false,
      controlsTutorial: false,
      progress: true,
      slideNumber: false,
      overview: true,
      navigationMode: "default",
      touch: false,
      hash: true,
      // Reveal Notes sends zero-based numeric hashes to its preview iframes.
      hashOneBasedIndex: !receiverView,
      transition: "slide",
      backgroundTransition: "none",
      scrollActivationWidth: null,
      keyboardCondition: keyboardAllowed,
      plugins: [window.RevealNotes],
    };

    try {
      await window.Reveal.initialize(config);
      window.Reveal.on("ready", announceSlide);
      window.Reveal.on("slidechanged", announceSlide);
      window.Reveal.on("slidechanged", scheduleOverviewLayout);
      window.Reveal.on("overviewshown", scheduleOverviewLayout);
      window.Reveal.on("overviewhidden", () => { clearOverviewLayout(); scheduleFit(); });
      window.Reveal.on("resumed", scheduleFit);

      window.addEventListener("resize", scheduleFit, { passive: true });
      window.addEventListener("resize", scheduleOverviewLayout, { passive: true });
      document.addEventListener("fullscreenchange", scheduleFit);
      document.addEventListener("load", (event) => {
        if (event.target instanceof HTMLImageElement) scheduleFit();
      }, true);
      if ("ResizeObserver" in window) {
        new ResizeObserver(scheduleFit).observe(revealRoot);
      }
      if (document.fonts?.ready) document.fonts.ready.then(scheduleFit);
      flushPendingRevealActions();
      announceSlide();
      scheduleFit();

      if (receiverView) {
        document.querySelector(".presentation-tools")?.remove();
        document.querySelector(".diagnostics")?.remove();
      }
    } catch (error) {
      console.error("Reveal.js initialization failed", error);
      if (status) status.textContent = `발표 화면을 시작할 수 없습니다: ${error.message}`;
    }
  }

  startPresentation();
})();
