import type { Metadata } from "next";
import { Nav } from "@/components/nav";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "IncidentOps", template: "%s · IncidentOps" },
  description: "Incidents, their investigations and what the agent did",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en">
      <body className="font-sans antialiased">
        <Nav />
        {/* Reports contain long paths, which would widen small screens. */}
        <main className="mx-auto max-w-5xl space-y-5 px-5 py-8 wrap-anywhere">
          {children}
        </main>
      </body>
    </html>
  );
}
