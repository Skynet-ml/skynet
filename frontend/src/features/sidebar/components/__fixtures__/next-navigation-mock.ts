/** A stand-in for next/navigation: the page is /dashboard until a test changes `at`, and each push is recorded. */
export const pushes: string[] = [];
export const at = { path: "/dashboard", search: "" };

const router = {
  back: () => {},
  forward: () => {},
  prefetch: () => {},
  push: (href: string) => {
    pushes.push(href);
  },
  refresh: () => {},
  replace: () => {},
};

/** Return the recording router. */
export function useRouter() {
  return router;
}

/** Return the page path. */
export function usePathname() {
  return at.path;
}

/** Return the search params, empty at first. */
export function useSearchParams() {
  return new URLSearchParams(at.search);
}
