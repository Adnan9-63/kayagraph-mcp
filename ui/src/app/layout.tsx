import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "KayaGraph MCP — AEC Procurement Audit & HITL Inspector",
  description:
    "Deterministic Z3 SMT Spec Compliance, 3-State Bid Leveling, Monte Carlo CPM Risk & Verified Citation Inspector",
  icons: {
    icon: "/favicon.svg",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#070B14] text-slate-100 antialiased selection:bg-amber-500/30 selection:text-amber-200">
        {children}
      </body>
    </html>
  );
}
