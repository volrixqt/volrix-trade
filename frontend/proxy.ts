import { NextResponse, type NextRequest } from "next/server";

import { HOST_SESSION_COOKIE, SESSION_COOKIE, SESSION_COOKIES, backendUrl } from "@/lib/backend";
import { localPath } from "@/lib/safe-url";

const PUBLIC_PAGES = new Set(["/login", "/setup"]);

async function backend(path: string, cookie?: string): Promise<Response | null> {
  try {
    return await fetch(backendUrl(path), {
      headers: cookie ? { cookie } : undefined,
      cache: "no-store",
      signal: AbortSignal.timeout(3000),
    });
  } catch {
    return null;
  }
}

function signIn(request: NextRequest): NextResponse {
  const { pathname, search } = request.nextUrl;
  if (pathname === "/login") return NextResponse.next();
  const url = new URL("/login", request.url);
  if (pathname !== "/" && !PUBLIC_PAGES.has(pathname)) url.searchParams.set("next", `${pathname}${search}`);
  return NextResponse.redirect(url);
}

export async function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;
  const goTo = (path: string) =>
    pathname === path ? NextResponse.next() : NextResponse.redirect(new URL(path, request.url));

  if (!SESSION_COOKIES.some((name) => request.cookies.has(name))) {
    const status = await backend("/api/setup/status");
    if (!status?.ok) {
      return PUBLIC_PAGES.has(pathname) ? NextResponse.next() : signIn(request);
    }
    const { initialized } = (await status.json()) as { initialized: boolean };
    return initialized ? signIn(request) : goTo("/setup");
  }

  if (PUBLIC_PAGES.has(pathname)) {
    const me = await backend("/api/auth/me", request.headers.get("cookie") ?? undefined);
    if (me?.ok) {
      const back = pathname === "/login" ? localPath(request.nextUrl.searchParams.get("next")) : "/";
      return NextResponse.redirect(new URL(back, request.url));
    }
    const response = NextResponse.next();
    if (me?.status === 401) {
      response.cookies.delete(SESSION_COOKIE);
      if (request.cookies.has(HOST_SESSION_COOKIE)) {
        response.cookies.set({
          name: HOST_SESSION_COOKIE,
          value: "",
          maxAge: 0,
          path: "/",
          secure: true,
          httpOnly: true,
          sameSite: "lax",
        });
      }
    }
    return response;
  }

  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!api/|_next/|healthz|oauth/token|oauth/register|.*\\..*).*)"],
};
