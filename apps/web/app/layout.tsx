import type { Metadata } from "next";
import { Space_Grotesk, JetBrains_Mono } from "next/font/google";
import "./globals.css";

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

const DESCRIPTION =
  "Ziro is a terminal agent runtime that runs on your machine. Memory, tools, guardrails, and MCP servers, configured in YAML files you can read.";

export const metadata: Metadata = {
  metadataBase: new URL("https://ziro-agent.com"),
  title: "Ziro: an agent that runs on your machine",
  description: DESCRIPTION,
  icons: { icon: "/favicon-512.png", apple: "/apple-touch-icon-180.png" },
  openGraph: {
    title: "Ziro",
    description: DESCRIPTION,
    url: "https://ziro-agent.com",
    siteName: "Ziro",
    images: ["/ziro-logo-full-dark.png"],
    type: "website",
  },
  twitter: { card: "summary_large_image", title: "Ziro", description: DESCRIPTION },
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${grotesk.variable} ${mono.variable}`}>
      <body>{children}</body>
    </html>
  );
}
