/* KILLUA BLITZ motion layer: GSAP + ScrollTrigger + Lenis (vendored locally). */
(function () {
  "use strict";

  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduced || !window.gsap) {
    document.documentElement.classList.add("no-motion");
    return;
  }

  var gsap = window.gsap;
  if (window.ScrollTrigger) gsap.registerPlugin(window.ScrollTrigger);
  document.documentElement.classList.add("motion-ready");

  /* Smooth scroll: Lenis driven by GSAP ticker, synced to ScrollTrigger. */
  var lenis = null;
  if (window.Lenis) {
    lenis = new window.Lenis({
      duration: 1.15,
      smoothWheel: true,
      smoothTouch: false,
      wheelMultiplier: 0.92,
      touchMultiplier: 1.0
    });
    if (window.ScrollTrigger) lenis.on("scroll", window.ScrollTrigger.update);
    gsap.ticker.add(function (time) { lenis.raf(time * 1000); });
    gsap.ticker.lagSmoothing(0);
    window.__kbLenis = lenis;
  }

  /* Scroll progress bar */
  var progress = document.createElement("div");
  progress.className = "scroll-progress";
  progress.setAttribute("aria-hidden", "true");
  document.body.appendChild(progress);
  gsap.to(progress, {
    scaleX: 1,
    ease: "none",
    scrollTrigger: { start: 0, end: "max", scrub: 0.25 }
  });

  /* Entrance choreography */
  var intro = gsap.timeline({ defaults: { ease: "power3.out" } });
  intro
    .from(".poster-hero", {
      y: 54, opacity: 0, scale: 0.975,
      clipPath: "inset(6% 3% 6% 3% round 28px)",
      duration: 1.05
    }, 0)
    .from(".poster-hero-copy", { x: -42, opacity: 0, duration: 0.8 }, 0.28)
    .from(".poster-hero-kicker", { y: 14, opacity: 0, duration: 0.55 }, 0.42)
    .from(".poster-hero-line", { y: 18, opacity: 0, duration: 0.65 }, 0.5)
    .from(".motion-ticker", { y: 22, opacity: 0, duration: 0.65 }, 0.55)
    .from(".topbar", { y: 34, opacity: 0, duration: 0.75 }, 0.62)
    .from(".brand-title", { x: -26, opacity: 0, letterSpacing: "0.28em", duration: 0.8 }, 0.72)
    .from(".hero-card", {
      y: 46, opacity: 0, scale: 0.96, rotateX: 7,
      transformPerspective: 900, duration: 0.78, stagger: 0.09
    }, 0.78);

  /* Poster parallax while scrolling away */
  gsap.to(".poster-hero", {
    yPercent: 7,
    scale: 1.035,
    ease: "none",
    scrollTrigger: {
      trigger: ".poster-hero",
      start: "top top",
      end: "bottom top",
      scrub: 0.6
    }
  });
  gsap.to(".poster-hero-copy", {
    y: -26,
    opacity: 0.72,
    ease: "none",
    scrollTrigger: {
      trigger: ".poster-hero",
      start: "top top",
      end: "bottom top",
      scrub: 0.6
    }
  });

  /* Infinite branding ticker */
  var track = document.querySelector(".motion-ticker-track");
  if (track) {
    gsap.to(track, { xPercent: -50, duration: 22, ease: "none", repeat: -1 });
  }

  /* Panel reveals */
  if (window.ScrollTrigger) {
    gsap.utils.toArray(".panel").forEach(function (panel) {
      gsap.from(panel, {
        y: 52,
        opacity: 0,
        scale: 0.982,
        rotateX: 3.5,
        transformPerspective: 1100,
        duration: 0.9,
        ease: "power3.out",
        scrollTrigger: {
          trigger: panel,
          start: "top 92%",
          once: true
        }
      });
    });

    gsap.utils.toArray(".chart-wrap").forEach(function (wrap) {
      gsap.from(wrap, {
        clipPath: "inset(0 100% 0 0 round 16px)",
        duration: 1.15,
        ease: "power3.inOut",
        scrollTrigger: { trigger: wrap, start: "top 90%", once: true }
      });
    });

    gsap.utils.toArray(".price-box, .mini-stat, .bd-row").forEach(function (el, i) {
      gsap.from(el, {
        y: 24,
        opacity: 0,
        duration: 0.65,
        delay: (i % 3) * 0.07,
        ease: "power2.out",
        scrollTrigger: { trigger: el, start: "top 96%", once: true }
      });
    });
  }

  /* Liquid-glass shine follows the pointer; subtle KPI tilt on desktop. */
  var finePointer = window.matchMedia("(pointer: fine)").matches;
  if (finePointer) {
    document.querySelectorAll(".glass").forEach(function (el) {
      el.addEventListener("pointermove", function (ev) {
        var r = el.getBoundingClientRect();
        el.style.setProperty("--mx", ((ev.clientX - r.left) / r.width * 100) + "%");
        el.style.setProperty("--my", ((ev.clientY - r.top) / r.height * 100) + "%");
      });
    });
    document.querySelectorAll(".hero-card").forEach(function (card) {
      card.addEventListener("pointermove", function (ev) {
        var r = card.getBoundingClientRect();
        var rx = ((ev.clientY - r.top) / r.height - 0.5) * -5;
        var ry = ((ev.clientX - r.left) / r.width - 0.5) * 7;
        gsap.to(card, {
          rotateX: rx, rotateY: ry, y: -4,
          transformPerspective: 850, duration: 0.45, ease: "power2.out"
        });
      });
      card.addEventListener("pointerleave", function () {
        gsap.to(card, { rotateX: 0, rotateY: 0, y: 0, duration: 0.7, ease: "elastic.out(1, 0.55)" });
      });
    });
  }

  /* Button micro-interactions */
  document.querySelectorAll(".btn, .range-btn").forEach(function (btn) {
    btn.addEventListener("pointerdown", function () {
      gsap.to(btn, { scale: 0.94, duration: 0.12, ease: "power2.out" });
    });
    ["pointerup", "pointerleave"].forEach(function (name) {
      btn.addEventListener(name, function () {
        gsap.to(btn, { scale: 1, duration: 0.45, ease: "elastic.out(1, 0.5)" });
      });
    });
  });

  /* KPI value pulse when live data changes */
  var lastPulse = {};
  document.querySelectorAll(".kpi-val").forEach(function (el) {
    var last = el.textContent;
    new MutationObserver(function () {
      if (el.textContent === last) return;
      last = el.textContent;
      var now = Date.now();
      if (lastPulse[el.id] && now - lastPulse[el.id] < 900) return;
      lastPulse[el.id] = now;
      gsap.fromTo(el,
        { y: 8, opacity: 0.35, scale: 0.985 },
        { y: 0, opacity: 1, scale: 1, duration: 0.55, ease: "power3.out" });
    }).observe(el, { childList: true, characterData: true, subtree: true });
  });

  /* Keep ScrollTrigger measurements honest after data/layout settles. */
  window.addEventListener("load", function () {
    if (window.ScrollTrigger) window.ScrollTrigger.refresh();
  });
  setTimeout(function () {
    if (window.ScrollTrigger) window.ScrollTrigger.refresh();
  }, 1400);
})();
