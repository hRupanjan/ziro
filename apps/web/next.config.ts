import type { NextConfig } from "next";

const DOCS = "https://docs.ziro-agent.com";

const nextConfig: NextConfig = {
  async redirects() {
    return [
      // /docs is a convenience shortcut to the documentation site. The :path*
      // form is what makes a deep link like /docs/guides/providers land on the
      // matching page instead of dumping the reader on the docs home page.
      { source: "/docs", destination: DOCS, permanent: true },
      { source: "/docs/:path*", destination: `${DOCS}/:path*`, permanent: true },
      // The docs site generates these from its pages.
      { source: "/:file(llms\\.txt|llms-full\\.txt)", destination: `${DOCS}/:file`, permanent: false },
    ];
  },

  async headers() {
    return [
      {
        // The install scripts are meant to be READ before they are piped into a
        // shell. Without this they download as an attachment; with it they open
        // as plain text in the browser, so "read it first" is a real option and
        // not just advice.
        source: "/:script(install\\.sh|install\\.ps1)",
        headers: [
          { key: "Content-Type", value: "text/plain; charset=utf-8" },
          { key: "Cache-Control", value: "public, max-age=300, must-revalidate" },
        ],
      },
      {
        // Config JSON Schemas for editors. yaml-language-server fetches them
        // directly; browser-based editors fetch cross-origin and need CORS.
        source: "/schemas/:path*",
        headers: [
          { key: "Content-Type", value: "application/schema+json; charset=utf-8" },
          { key: "Access-Control-Allow-Origin", value: "*" },
          { key: "Cache-Control", value: "public, max-age=300, must-revalidate" },
        ],
      },
    ];
  },
};

export default nextConfig;
