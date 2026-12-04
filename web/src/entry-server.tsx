/**
 * Build-time prerender (#84): the public pages as HTML with their full text, so search
 * engines, link previews and the chatbot's website crawler read them without JavaScript.
 * scripts/prerender.mjs calls this after `vite build --ssr`.
 */
import { renderToString } from "react-dom/server";
import { App } from "./App";
import { treks } from "./content/treks";
import { titles } from "./pages/titles";

export interface Route {
  path: string;
  title: string;
}

export const routes: Route[] = [
  { path: "/", title: titles.home },
  { path: "/about", title: titles.about },
  ...treks.map((t) => ({ path: `/treks/${t.slug}`, title: titles.trek(t) })),
];

export function render(path: string): string {
  return renderToString(<App path={path} />);
}
