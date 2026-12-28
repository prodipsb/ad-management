import { NextResponse, type NextRequest } from "next/server";

// The csrf_token cookie lives as long as the session (refresh token), so it marks "has a session".
// The API still checks every request; this only avoids flashing protected pages at signed-out users.
export function middleware(req: NextRequest) {
  const { pathname } = req.nextUrl;
  if (pathname.startsWith("/login")) return NextResponse.next();
  if (!req.cookies.get("csrf_token")) {
    const url = req.nextUrl.clone();
    url.pathname = "/login";
    url.search = pathname === "/" ? "" : `?next=${encodeURIComponent(pathname)}`;
    return NextResponse.redirect(url);
  }
  return NextResponse.next();
}

export const config = { matcher: ["/((?!api|_next|favicon.ico|icon.svg).*)"] };
