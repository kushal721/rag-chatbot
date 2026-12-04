import { useEffect, useRef } from "react";
import { AdminApp } from "./admin/AdminApp";
import { ChatProvider } from "./chat/ChatProvider";
import { Layout } from "./components/Layout";
import { findTrek } from "./content/treks";
import { About } from "./pages/About";
import { Home } from "./pages/Home";
import { NotFound } from "./pages/NotFound";
import { TrekPage } from "./pages/TrekPage";
import { RouterProvider, useRouter } from "./router";

function Page() {
  const { path } = useRouter();
  if (path === "/" || path === "") return <Home />;
  if (path === "/about") return <About />;
  const trek = /^\/treks\/([a-z0-9-]+)\/?$/.exec(path);
  if (trek) {
    const found = findTrek(trek[1]!);
    if (found) return <TrekPage trek={found} />;
  }
  return <NotFound />;
}

/** After client-side navigation, move focus to the page so screen readers start there. */
function FocusOnNavigate() {
  const { path } = useRouter();
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    if (!window.location.hash) document.getElementById("main")?.focus({ preventScroll: true });
  }, [path]);
  return null;
}

function Site() {
  const { path } = useRouter();
  // The admin side has its own layout and no chat widget.
  if (path === "/admin" || path.startsWith("/admin/")) return <AdminApp />;
  return (
    <ChatProvider>
      <FocusOnNavigate />
      <Layout>
        <Page />
      </Layout>
    </ChatProvider>
  );
}

export function App({ path }: { path?: string }) {
  return (
    <RouterProvider initialPath={path}>
      <Site />
    </RouterProvider>
  );
}
