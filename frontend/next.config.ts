import type { NextConfig } from "next";

// The browser only talks to this server, so the API needs no CORS settings.
// `next build` stores the value: build again after changing it.
const apiUrl = process.env.INCIDENTOPS_API_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  rewrites() {
    return [{ source: "/api/:path*", destination: `${apiUrl}/api/:path*` }];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
