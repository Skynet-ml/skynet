/** A stand-in for next/navigation: the page is /dashboard and each push is recorded. */
export const pushes: string[] = [];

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

/** Return the fixed page path. */
export function usePathname() {
  return "/dashboard";
}

/** Return empty search params. */
export function useSearchParams() {
  return new URLSearchParams();
}
