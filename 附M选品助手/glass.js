import { LiquidGlass } from "./glass-engine.js";

const canvas = document.querySelector("#glass-scene");
const reducedTransparency = matchMedia("(prefers-reduced-transparency: reduce)");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const compact = matchMedia("(max-width: 700px)");
const art = new Image();
let engine;

function refreshWallpaper() {
  if (!engine) return;

  const surface = document.createElement("canvas");
  const width = surface.width = innerWidth;
  const height = surface.height = innerHeight;
  const ctx = surface.getContext("2d");
  const scale = Math.max(width / art.naturalWidth, height / art.naturalHeight);
  const artWidth = art.naturalWidth * scale;
  const artHeight = art.naturalHeight * scale;
  ctx.drawImage(art, (width - artWidth) * (compact.matches ? .76 : .5),
    (height - artHeight) * .5, artWidth, artHeight);

  const shade = ctx.createLinearGradient(0, 0, width, 0);
  shade.addColorStop(0, "rgba(8, 22, 52, .12)");
  shade.addColorStop(1, "rgba(8, 22, 52, .32)");
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, width, height);
  engine.setSource(surface);
}

function configureGlass() {
  if (reducedTransparency.matches) {
    engine?.destroy();
    engine = undefined;
    return;
  }
  if (engine || !art.naturalWidth) return;
  const liquid = new LiquidGlass(canvas, {
    mode: "dark",
    refraction: 34,
    dispersion: .16,
    bezel: 20,
    frost: 16,
    liquid: !reducedMotion.matches,
  });
  if (liquid.failed) return;
  engine = liquid;
  engine.scan(document.body);
  refreshWallpaper();
}

document.addEventListener("glasslayoutchange", () => engine?.scan(document.body));
let resizeFrame;
window.addEventListener("resize", () => {
  cancelAnimationFrame(resizeFrame);
  resizeFrame = requestAnimationFrame(refreshWallpaper);
});
canvas.addEventListener("webglcontextlost", event => {
  event.preventDefault();
  engine?.destroy();
  engine = undefined;
});
canvas.addEventListener("webglcontextrestored", configureGlass);
reducedTransparency.addEventListener("change", configureGlass);
reducedMotion.addEventListener("change", () => engine?.set({ liquid: !reducedMotion.matches }));
art.addEventListener("load", configureGlass, { once: true });
art.src = "/buyer-wallpaper.jpg";
