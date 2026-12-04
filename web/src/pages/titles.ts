/** Page titles in one place: the pages set them in the browser, the prerender writes them. */
import { business } from "../content/business";
import type { Trek } from "../content/treks";

export const titles = {
  home: `${business.name} — guided treks in Nepal`,
  about: `About us — ${business.name}`,
  notFound: `Page not found — ${business.name}`,
  trek: (trek: Trek) => `${trek.title} — ${business.name}`,
};
