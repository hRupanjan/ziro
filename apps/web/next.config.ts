import type { NextConfig } from "next";

const nextConfig: NextConfig = {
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
    ];
  },
};

export default nextConfig;
