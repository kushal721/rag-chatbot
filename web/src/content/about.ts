/** The About page, read from data/sample-docs/about-us.md (what the chatbot knows too). */
import source from "../../../data/sample-docs/about-us.md?raw";
import { parseMarkdown, sections } from "./markdown";

const doc = parseMarkdown(source);

export const about = {
  title: doc.title,
  // Contact details come from business.json and are shown in the footer and contact block.
  sections: sections(doc.blocks).filter((s) => s.heading !== "Contact us"),
};
