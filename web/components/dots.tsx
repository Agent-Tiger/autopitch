"use client";

import { useEffect, useRef } from "react";

/** Dot art for the title: scattered points (raw information) settle into ordered strands (an argument). */
export default function Dots({ className }: { className?: string }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    // A fixed pseudo-random sequence, so the picture is the same on every visit.
    let seed = 7;
    const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    const ROWS = 24, COLS = 150;
    const points = Array.from({ length: ROWS * COLS }, (_, n) => ({
      u: (n % COLS) / (COLS - 1), v: Math.floor(n / COLS) / (ROWS - 1), dx: rand() - 0.5, dy: rand() - 0.5, phase: rand() * Math.PI * 2,
    }));
    let width = 0, height = 0, frame = 0, visible = true;
    const draw = (t: number) => {
      ctx.clearRect(0, 0, width, height);
      for (const p of points) {
        const noise = Math.pow(Math.max(0, 1 - p.u / 0.62), 1.6);   // 1 on the left, 0 once ordered
        const spread = Math.sin(Math.PI * Math.pow(p.u, 0.85)) * height * 0.34;
        const x = p.u * width + p.dx * noise * width * 0.12 + Math.sin(t / 2600 + p.phase) * noise * 9;
        const y = height * 0.52 + Math.sin(p.u * 5.2 - t / 4200) * height * 0.09 * (1 - p.u) + (p.v - 0.5) * 2 * spread
          + p.dy * noise * height * 0.85 + Math.cos(t / 2100 + p.phase) * noise * 7;
        const alpha = (0.75 - noise * 0.45) * (0.35 + 0.65 * Math.sin(Math.PI * Math.min(1, Math.max(0, p.u * 1.02))));
        ctx.fillStyle = p.u > 0.93 && Math.abs(p.v - 0.5) < 0.08 ? "rgba(224,112,42,0.95)" : `rgba(237,237,237,${alpha.toFixed(3)})`;
        ctx.fillRect(x, y, 1.6, 1.6);
      }
    };
    const loop = (t: number) => { if (visible) draw(t); frame = requestAnimationFrame(loop); };
    const resize = () => {
      const scale = window.devicePixelRatio || 1;
      width = canvas.clientWidth; height = canvas.clientHeight;
      canvas.width = width * scale; canvas.height = height * scale;
      ctx.setTransform(scale, 0, 0, scale, 0, 0);
      draw(0);
    };
    const seen = new IntersectionObserver(([e]) => { visible = e.isIntersecting; });
    seen.observe(canvas);
    window.addEventListener("resize", resize);
    resize();
    if (!still) frame = requestAnimationFrame(loop);
    return () => { cancelAnimationFrame(frame); seen.disconnect(); window.removeEventListener("resize", resize); };
  }, []);
  return <canvas ref={ref} className={className} aria-hidden="true" />;
}
