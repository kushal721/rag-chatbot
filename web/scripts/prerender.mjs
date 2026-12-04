// Writes the prerendered public pages into dist/ (#84). Run after `vite build` and
// `vite build --ssr src/entry-server.tsx --outDir dist-server` (npm run build does both).
//   dist/index.html, dist/about.html, dist/treks/<slug>.html  full text + own <title>
//   dist/app.html                                            empty shell for /admin and 404s
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const dist = join(web, "dist");
const { render, routes } = await import(join(web, "dist-server", "entry-server.js"));

const ROOT = '<div id="root"></div>';
const template = await readFile(join(dist, "index.html"), "utf8");
if (!template.includes(ROOT)) throw new Error(`dist/index.html has no ${ROOT}`);
const escape = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

await writeFile(join(dist, "app.html"), template);
for (const { path, title } of routes) {
  const html = template
    .replace(ROOT, `<div id="root">${render(path)}</div>`)
    .replace(/<title>[^<]*<\/title>/, `<title>${escape(title)}</title>`);
  const file = path === "/" ? join(dist, "index.html") : join(dist, `${path.slice(1)}.html`);
  await mkdir(dirname(file), { recursive: true });
  await writeFile(file, html);
  console.log(`prerendered ${path}`);
}
