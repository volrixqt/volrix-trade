import type { NextConfig } from "next";

const backendUrl = process.env.BACKEND_URL ?? "http://backend:8000";
const development = process.env.NODE_ENV === "development";

const contentSecurityPolicy = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${development ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  `connect-src 'self'${development ? " ws: wss:" : ""}`,
  "worker-src 'self' blob:",
  "manifest-src 'self'",
  "frame-src 'none'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: contentSecurityPolicy },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
];

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  output: "standalone",
  poweredByHeader: false,
  devIndicators: { position: "bottom-right" },
  async redirects() {
    const dialogs = [
      { source: "/connections/brokers/new", destination: "/connections/brokers?add=1", permanent: false },
      { source: "/connections/brokers/:id(\\d+)", destination: "/connections/brokers?account=:id", permanent: false },
      { source: "/pnl", destination: "/?mtm=1", permanent: false },
    ];
    const instruments = ["/instruments", "/connections/instruments"].flatMap((source) =>
      [source, `${source}/:path+`].map((path) => ({
        source: path,
        destination: "/?settings=instruments",
        permanent: false,
      })),
    );
    return [
      ...dialogs,
      ...instruments,
      ...["brokers", "streams", "history"].flatMap((tab) => [
        { source: `/${tab}`, destination: `/connections/${tab}`, permanent: false },
        { source: `/${tab}/:path+`, destination: `/connections/${tab}/:path+`, permanent: false },
      ]),
    ];
  },
  async headers() {
    return [
      { source: "/((?!api/).*)", headers: securityHeaders },
      {
        source: "/((?!api/).*)",
        has: [{ type: "header", key: "x-forwarded-proto", value: "https" }],
        headers: [{ key: "Strict-Transport-Security", value: "max-age=31536000" }],
      },
    ];
  },
  async rewrites() {
    return [
      "/api/:path*",
      "/.well-known/oauth-protected-resource",
      "/.well-known/oauth-protected-resource/:path*",
      "/.well-known/oauth-authorization-server",
      "/.well-known/oauth-authorization-server/:path*",
      "/oauth/token",
      "/oauth/register",
    ].map((source) => ({ source, destination: `${backendUrl}${source}` }));
  },
};

export default nextConfig;
