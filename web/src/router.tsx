/**
 * A tiny client-side router (pathname + hash) so the site needs no router dependency.
 * Public pages are prerendered at build time; Vercel sends every other path to app.html.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type AnchorHTMLAttributes,
  type MouseEvent,
  type ReactNode,
} from "react";

interface Router {
  path: string;
  navigate: (to: string) => void;
}

const RouterContext = createContext<Router>({ path: "/", navigate: () => {} });

/** A prerendered file's URL as its page: `/about.html` → `/about`, `/index.html` → `/`. */
export function pagePath(pathname: string): string {
  return pathname.replace(/(\/index)?\.html$/, "") || "/";
}

function scrollToHash(hash: string): void {
  if (!hash) {
    window.scrollTo?.(0, 0);
    return;
  }
  const target = document.getElementById(decodeURIComponent(hash.slice(1)));
  target?.scrollIntoView?.({ behavior: "smooth", block: "start" });
}

/** `initialPath` renders a page without a browser (the build-time prerender, #84). */
export function RouterProvider({ children, initialPath }: { children: ReactNode; initialPath?: string }) {
  const [path, setPath] = useState(() => pagePath(initialPath ?? window.location.pathname));

  useEffect(() => {
    const onPop = () => setPath(pagePath(window.location.pathname));
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const navigate = useCallback((to: string) => {
    const url = new URL(to, window.location.origin);
    window.history.pushState(null, "", url.pathname + url.hash);
    setPath(url.pathname);
    // After the new page has rendered.
    requestAnimationFrame(() => scrollToHash(url.hash));
  }, []);

  const value = useMemo(() => ({ path, navigate }), [path, navigate]);
  return <RouterContext.Provider value={value}>{children}</RouterContext.Provider>;
}

export function useRouter(): Router {
  return useContext(RouterContext);
}

type LinkProps = AnchorHTMLAttributes<HTMLAnchorElement> & { to: string };

/** An <a> that navigates without a page load (modifier clicks still open a new tab). */
export function Link({ to, onClick, children, ...rest }: LinkProps) {
  const { navigate } = useRouter();
  const handle = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    event.preventDefault();
    navigate(to);
  };
  return (
    <a href={to} onClick={handle} {...rest}>
      {children}
    </a>
  );
}
