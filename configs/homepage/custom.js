/* ==========================================================================
   FEDORA · QUADLET HOMELAB — AMBIENT EMBER CANVAS, HERO BAR & CARD SPOTLIGHT
   Zero external dependencies, 100% offline/local.
   ========================================================================== */

(() => {
  if (window.__homelabHubInit) return;
  window.__homelabHubInit = true;

  function mountParticles() {
    if (document.getElementById("hub-ambient-canvas")) return;
    const canvas = document.createElement("canvas");
    canvas.id = "hub-ambient-canvas";
    document.body.prepend(canvas);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const palette = ["#e5a94c", "#9d7cd8", "#6ec49c", "#7aa2c4"];
    const dots = Array.from({ length: 30 }, (_, i) => ({
      x: Math.random(),
      y: Math.random(),
      vx: (Math.random() - 0.5) * 0.00018,
      vy: (Math.random() - 0.5) * 0.00018,
      r: 0.9 + (i % 3) * 0.55,
      a: 0.12 + (i % 4) * 0.04,
      c: palette[i % palette.length],
    }));

    function resize() {
      canvas.width = window.innerWidth;
      canvas.height = window.innerHeight;
    }
    resize();
    window.addEventListener("resize", resize);

    function frame() {
      if (!document.hidden) {
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        for (const d of dots) {
          d.x = (d.x + d.vx + 1) % 1;
          d.y = (d.y + d.vy + 1) % 1;
          ctx.beginPath();
          ctx.arc(d.x * canvas.width, d.y * canvas.height, d.r, 0, Math.PI * 2);
          ctx.fillStyle = d.c;
          ctx.globalAlpha = d.a;
          ctx.fill();
        }
      }
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }

  function mountHeroBar() {
    if (document.getElementById("homelab-hero")) return;
    const infoBar = document.getElementById("information-widgets");
    const anchor = infoBar || document.getElementById("services");
    if (!anchor || !anchor.parentNode) return;

    const hero = document.createElement("section");
    hero.id = "homelab-hero";

    const portSuffix = window.location.port ? `:${window.location.port}` : "";
    const mkUrl = (sub) => `https://${sub}.localhost${portSuffix}`;

    hero.innerHTML = `
      <div class="hl-hero-left">
        <div class="hl-eyebrow">
          <span class="hl-title">FEDORA · HOMELAB HUB</span>
          <span class="hl-pill"><span class="hl-dot"></span>ROOTLESS · DEV-NET</span>
        </div>
        <div class="hl-time-row">
          <span class="hl-clock" id="hl-clock">--:--:--</span>
          <span class="hl-date" id="hl-date">---</span>
        </div>
      </div>
      <div class="hl-actions">
        <a class="hl-btn hl-btn-primary" href="${mkUrl("grafana")}" target="_blank" rel="noreferrer">Grafana ↗</a>
        <a class="hl-btn" href="${mkUrl("dns")}" target="_blank" rel="noreferrer">AdGuard ↗</a>
        <a class="hl-btn" href="${mkUrl("search")}" target="_blank" rel="noreferrer">SearXNG ↗</a>
        <a class="hl-btn" href="${mkUrl("ntfy")}" target="_blank" rel="noreferrer">Ntfy ↗</a>
      </div>
    `;

    if (infoBar && infoBar.nextSibling) {
      infoBar.parentNode.insertBefore(hero, infoBar.nextSibling);
    } else {
      anchor.parentNode.insertBefore(hero, anchor);
    }

    const tick = () => {
      const now = new Date();
      const clockEl = document.getElementById("hl-clock");
      const dateEl = document.getElementById("hl-date");
      if (clockEl) {
        clockEl.textContent = now.toLocaleTimeString("en-GB", { hour12: false });
      }
      if (dateEl) {
        dateEl.textContent = now.toLocaleDateString("en-US", {
          weekday: "short",
          month: "short",
          day: "numeric",
          year: "numeric",
        });
      }
    };
    tick();
    setInterval(tick, 1000);
  }

  function bindSpotlight() {
    document.addEventListener("pointermove", (ev) => {
      const card = ev.target && ev.target.closest ? ev.target.closest(".service-card, .bookmark") : null;
      if (!card) return;
      const rect = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${ev.clientX - rect.left}px`);
      card.style.setProperty("--my", `${ev.clientY - rect.top}px`);
    });
  }

  function boot() {
    mountParticles();
    mountHeroBar();
    bindSpotlight();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  const obs = new MutationObserver(() => {
    if (!document.getElementById("homelab-hero")) mountHeroBar();
  });
  obs.observe(document.documentElement, { childList: true, subtree: true });
})();
