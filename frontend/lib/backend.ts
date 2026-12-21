export const SESSION_COOKIE = "volrix_session";
export const HOST_SESSION_COOKIE = `__Host-${SESSION_COOKIE}`;
export const SESSION_COOKIES = [HOST_SESSION_COOKIE, SESSION_COOKIE];

export function backendUrl(path: string): string {
  return `${process.env.BACKEND_URL ?? "http://backend:8000"}${path}`;
}
