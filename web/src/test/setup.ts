import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => {
  cleanup();
  // Absent in `@vitest-environment node` tests (the prerender runs without a browser).
  globalThis.sessionStorage?.clear();
  globalThis.localStorage?.clear();
});
