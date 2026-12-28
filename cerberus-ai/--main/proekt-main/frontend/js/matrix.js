/* Фон: сеть узлов, как wireframe на логотипе. */
(function () {
  "use strict";
  const c = document.createElement("canvas");
  c.id = "matrixBg";
  c.setAttribute("aria-hidden", "true");
  document.body.prepend(c);
  const g = c.getContext("2d");
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let w, h, nodes, last = 0;
  function resize() {
    w = c.width = innerWidth;
    h = c.height = innerHeight;
    nodes = Array.from({ length: Math.min(80, Math.round(w * h / 18000)) }, () => ({
      x: Math.random() * w, y: Math.random() * h,
      vx: (Math.random() - 0.5) * 0.5, vy: (Math.random() - 0.5) * 0.5,
    }));
    draw();
  }
  function draw() {
    g.clearRect(0, 0, w, h);
    g.fillStyle = "#3fa6ff";
    nodes.forEach((a, i) => {
      g.fillRect(a.x - 1, a.y - 1, 2, 2);
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j], d = Math.hypot(a.x - b.x, a.y - b.y);
        if (d < 140) {
          g.strokeStyle = "rgba(40,130,255," + 0.35 * (1 - d / 140) + ")";
          g.beginPath(); g.moveTo(a.x, a.y); g.lineTo(b.x, b.y); g.stroke();
        }
      }
    });
  }
  function tick(t) {
    requestAnimationFrame(tick);
    if (t - last < 50) return; // 20 FPS, чтобы не грузить CPU
    last = t;
    for (const n of nodes) {
      n.x += n.vx; n.y += n.vy;
      if (n.x < 0 || n.x > w) n.vx *= -1;
      if (n.y < 0 || n.y > h) n.vy *= -1;
    }
    draw();
  }
  addEventListener("resize", resize);
  resize();
  if (!still) requestAnimationFrame(tick);
})();
