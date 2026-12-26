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

const TITLE = "Ziro: an agent team that answers to you";
const DESCRIPTION =
  "An open-source agent team for your terminal. It runs on your machine, works with any model, and follows permissions, sandboxing and settings you can read and change.";
const OG_ALT = "The Ziro mark, a neon Z held level inside two tilted gyroscope rings.";

export const metadata: Metadata = {
  metadataBase: new URL("https://ziro-agent.com"),
  title: TITLE,
  description: DESCRIPTION,
  alternates: { canonical: "/" },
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

export const viewport: Viewport = { themeColor: "#0e100f", colorScheme: "dark" };

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${grotesk.variable} ${mono.variable}`}>
      <body>{children}</body>
      {GA_ID ? <GoogleAnalytics gaId={GA_ID} /> : null}
    </html>
  );
}
