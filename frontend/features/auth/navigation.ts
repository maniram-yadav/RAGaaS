/** Navigates with a full page load. Its own module so tests can replace it. */
export function hardNavigate(path: string): void {
  window.location.assign(path);
}
