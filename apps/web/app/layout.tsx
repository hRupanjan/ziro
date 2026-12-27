import type { Metadata, Viewport } from "next";
import { Space_Grotesk, JetBrains_Mono } from "next/font/google";
import { GoogleAnalytics } from "@next/third-parties/google";
import "./globals.css";

// Set NEXT_PUBLIC_GA_ID to switch analytics on. Unset (local dev, previews, a
// fork) means the tag never loads at all, rather than loading and reporting to
// nowhere. NEXT_PUBLIC_ values are inlined at build time, so changing it in
// Vercel needs a redeploy to take effect.
const GA_ID = process.env.NEXT_PUBLIC_GA_ID;

const grotesk = Space_Grotesk({
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  variable: "--font-grotesk",
  display: "swap",
});

const mono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-mono",
  display: "swap",
});

const TITLE = "Ziro: open-source AI agents for your terminal";
const DESCRIPTION =
  "Open-source AI agents for coding and research in your terminal. Ziro runs on your machine, works with any model, and follows rules you can read and change.";
const OG_ALT = "The Ziro mark, a neon Z held level inside two tilted gyroscope rings.";

export const metadata: Metadata = {
  metadataBase: new URL("https://ziro-agent.com"),
  title: TITLE,
  description: DESCRIPTION,
  alternates: { canonical: "/" },
  robots: { index: true, follow: true, "max-image-preview": "large" },
  icons: { icon: "/favicon-512.png", apple: "/apple-touch-icon-180.png" },
  openGraph: {
    title: TITLE,
    description: DESCRIPTION,
    url: "https://ziro-agent.com",
    siteName: "Ziro",
    images: [{ url: "/og.png", width: 1200, height: 630, alt: OG_ALT }],
    type: "website",
  },
  twitter: {
    card: "summary_large_image",
    title: TITLE,
    description: DESCRIPTION,
    images: [{ url: "/og.png", alt: OG_ALT }],
  },
};

// Structured data for search engines. Only facts the site or the package shows:
// no ratings, because there are none.
const SITE = "https://ziro-agent.com";
const REPO = "https://github.com/hRupanjan/ziro";
const JSON_LD = JSON.stringify({
  "@context": "https://schema.org",
  "@graph": [
    {
      "@type": "Organization",
      "@id": `${SITE}/#org`,
      name: "Ziro",
      url: SITE,
      logo: `${SITE}/favicon-512.png`,
      sameAs: [REPO, "https://pypi.org/project/ziro/"],
    },
    { "@type": "WebSite", "@id": `${SITE}/#site`, name: "Ziro", url: SITE, publisher: { "@id": `${SITE}/#org` } },
    {
      "@type": "SoftwareApplication",
      "@id": `${SITE}/#app`,
      name: "Ziro",
      description: DESCRIPTION,
      url: SITE,
      image: `${SITE}/og.png`,
      applicationCategory: "DeveloperApplication",
      operatingSystem: "macOS, Linux, Windows",
      softwareRequirements: "Python 3.11.9 or newer",
      downloadUrl: "https://pypi.org/project/ziro/",
      softwareHelp: "https://docs.ziro-agent.com",
      license: `${REPO}/blob/master/LICENSE`,
      offers: { "@type": "Offer", price: 0, priceCurrency: "USD" },
      publisher: { "@id": `${SITE}/#org` },
    },
    {
      "@type": "VideoObject",
      name: "Ziro launch film",
      description:
        "Five everyday problems with AI agents, drawn in one ink line. Each one is rewound and told again with Ziro, which asks before it deletes, remembers your project, takes a turn mid-task and switches models.",
      thumbnailUrl: `${SITE}/ziro-launch-poster.jpg`,
      contentUrl: `${SITE}/ziro-launch.mp4`,
      uploadDate: "2026-12-27T00:00:00Z",
      duration: "PT1M8S",
      publisher: { "@id": `${SITE}/#org` },
    },
  ],
});

export const viewport: Viewport = { themeColor: "#0e100f", colorScheme: "dark" };

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${grotesk.variable} ${mono.variable}`}>
      <body>
        {children}
        <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON_LD }} />
      </body>
      {GA_ID ? <GoogleAnalytics gaId={GA_ID} /> : null}
    </html>
  );
}
