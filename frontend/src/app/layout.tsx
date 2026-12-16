import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "KoreAI Control Center",
  description: "Status and supervision interface for the KoreAI platform",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="bg-zinc-950 font-sans text-zinc-50 antialiased">{children}</body>
    </html>
  );
}
