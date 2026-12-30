/** Store a choice in the cookie that the app reads, and load the page again. */
export function switchTo(name: "app_locale" | "app_color_theme", value: string) {
  document.cookie = `${name}=${value}; path=/; max-age=31536000; samesite=lax`;
  window.location.reload();
}
